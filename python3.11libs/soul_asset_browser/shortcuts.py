"""Custom multi-combo shortcut registry, Houdini dispatcher, and Preferences UI."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ShortcutAction:
    id: str
    label: str
    description: str
    defaults: Tuple[str, ...]


# Default bindings intentionally avoid standard Houdini keys and SoulShot's Alt+Q/W/E.
SHORTCUT_ACTIONS: Tuple[ShortcutAction, ...] = (
    ShortcutAction(
        id='quick_search',
        label='Quick Search Assets',
        description='Open an FX-Console-style asset search palette at the cursor to place assets directly into the network.',
        defaults=('Ctrl+Shift+Space',),
    ),
    ShortcutAction(
        id='toggle_panel',
        label='Toggle Asset Browser Tab',
        description='Flip between SoulAssetLib and the tab you had open previously (e.g. Parameter Interface).',
        defaults=('Alt+Shift+A',),
    ),
    ShortcutAction(
        id='open_floating_browser',
        label='Open Floating Asset Browser',
        description='Open or raise a floating SoulAssetLib window.',
        defaults=(),
    ),
    ShortcutAction(
        id='save_incremental',
        label='Save Incremental [Soul]',
        description='Save an incremental version of the current .hip scene.',
        defaults=(),
    ),
    ShortcutAction(
        id='project_vars',
        label='Project Variables & File Links',
        description='Open the Project Variables & File Link Manager dialog.',
        defaults=(),
    ),
    ShortcutAction(
        id='relink_files',
        label='Relink Files',
        description='Open the Relink Files dialog.',
        defaults=(),
    ),
    ShortcutAction(
        id='collect_files',
        label='Collect Files',
        description='Open the Collect Files dialog.',
        defaults=(),
    ),
)

_ACTION_MAP: Dict[str, ShortcutAction] = {a.id: a for a in SHORTCUT_ACTIONS}

RESERVED_EXTERNAL_SHORTCUTS: Dict[str, str] = {
    'Alt+Q': 'SoulShot',
    'Alt+W': 'SoulShot',
    'Alt+E': 'SoulShot',
}

_MODIFIER_ORDER = ('Ctrl', 'Alt', 'Shift', 'Meta')
_MODIFIER_ALIASES = {
    'ctrl': 'Ctrl',
    'control': 'Ctrl',
    'alt': 'Alt',
    'option': 'Alt',
    'shift': 'Shift',
    'meta': 'Meta',
    'cmd': 'Meta',
    'super': 'Meta',
    'win': 'Meta',
}
_KEY_ALIASES = {
    'space': 'Space',
    'spacebar': 'Space',
    'return': 'Return',
    'enter': 'Return',
    'esc': 'Escape',
    'escape': 'Escape',
    'tab': 'Tab',
    'backtab': 'Backtab',
    'backspace': 'Backspace',
    'del': 'Delete',
    'delete': 'Delete',
    'ins': 'Insert',
    'insert': 'Insert',
    'home': 'Home',
    'end': 'End',
    'pgup': 'PgUp',
    'pageup': 'PgUp',
    'pgdown': 'PgDown',
    'pagedown': 'PgDown',
    'up': 'Up',
    'down': 'Down',
    'left': 'Left',
    'right': 'Right',
    'plus': 'Plus',
    'minus': 'Minus',
    'slash': '/',
    'backslash': '\\',
    'comma': ',',
    'period': '.',
}


def default_shortcuts() -> Dict[str, List[str]]:
    """Return a fresh dict of default shortcut lists keyed by action id."""
    return {action.id: list(action.defaults) for action in SHORTCUT_ACTIONS}


def normalize_combo(combo: str) -> str:
    """Canonicalize a shortcut string like 'shift + ctrl + space' -> 'Ctrl+Shift+Space'."""
    if not isinstance(combo, str):
        return ''
    text = combo.strip()
    if not text:
        return ''

    # Preserve a literal trailing '+' (e.g. 'Ctrl++').
    trailing_plus = text.endswith('++') or text == '+'
    if text == '+':
        return '+'
    if text.endswith('++'):
        parts = [p.strip() for p in text[:-2].split('+') if p.strip()]
        parts.append('+')
    else:
        parts = [p.strip() for p in text.split('+') if p.strip()]

    if trailing_plus and not parts:
        return '+'

    mods = set()
    key = ''
    for token in parts:
        mod = _MODIFIER_ALIASES.get(token.casefold())
        if mod:
            mods.add(mod)
        else:
            key = token

    if not key:
        return ''

    low = key.casefold()
    if low in _KEY_ALIASES:
        norm_key = _KEY_ALIASES[low]
    elif len(key) == 1:
        norm_key = key.upper()
    elif low.startswith('f') and low[1:].isdigit():
        norm_key = 'F' + low[1:]
    else:
        norm_key = key[0].upper() + key[1:]

    ordered_mods = [m for m in _MODIFIER_ORDER if m in mods]
    return '+'.join(ordered_mods + [norm_key])


def normalize_bindings(raw: Optional[dict]) -> Dict[str, List[str]]:
    """Merge user-saved shortcut dict with defaults, deduplicating combos per action."""
    defaults = default_shortcuts()
    if not isinstance(raw, dict):
        return defaults

    out: Dict[str, List[str]] = {}
    for action in SHORTCUT_ACTIONS:
        if action.id not in raw:
            out[action.id] = list(defaults[action.id])
            continue
        val = raw[action.id]
        if isinstance(val, str):
            items = [val]
        elif isinstance(val, (list, tuple)):
            items = list(val)
        else:
            items = list(defaults[action.id])
        seen = set()
        cleaned: List[str] = []
        for item in items:
            norm = normalize_combo(item)
            if norm and norm not in seen:
                seen.add(norm)
                cleaned.append(norm)
        out[action.id] = cleaned
    return out


def detect_conflicts(bindings: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """Return human-readable conflict warnings keyed by action_id."""
    warnings: Dict[str, List[str]] = {}
    owners: Dict[str, List[str]] = {}
    for action in SHORTCUT_ACTIONS:
        for combo in bindings.get(action.id, ()):
            norm = normalize_combo(combo)
            if not norm:
                continue
            owners.setdefault(norm, []).append(action.id)

    for action in SHORTCUT_ACTIONS:
        action_warnings: List[str] = []
        for combo in bindings.get(action.id, ()):
            norm = normalize_combo(combo)
            if not norm:
                continue
            reserved_owner = RESERVED_EXTERNAL_SHORTCUTS.get(norm)
            if reserved_owner:
                action_warnings.append(f'{norm} conflicts with {reserved_owner}')
            other_ids = [aid for aid in owners.get(norm, ()) if aid != action.id]
            if other_ids:
                names = ', '.join(_ACTION_MAP[aid].label for aid in other_ids)
                action_warnings.append(f'{norm} is also bound to {names}')
        if action_warnings:
            warnings[action.id] = action_warnings
    return warnings


def _default_config_path() -> str:
    pkg_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(pkg_root, 'user_libraries.json')


def load_shortcuts_from_config(config_path: Optional[str] = None) -> Dict[str, List[str]]:
    """Load shortcut bindings from user_libraries.json (falling back to defaults)."""
    path = config_path or _default_config_path()
    try:
        if os.path.isfile(path):
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return normalize_bindings(data.get('shortcuts'))
    except Exception:
        pass
    return default_shortcuts()


def run_action(action_id: str) -> bool:
    """Execute a registered SoulAssetLib shortcut action by id."""
    if action_id == 'quick_search':
        from .quick_search import show_quick_search
        show_quick_search()
        return True
    if action_id == 'toggle_panel':
        from .pane_toggle import toggle_asset_browser
        toggle_asset_browser(focus_search=True)
        return True
    if action_id == 'open_floating_browser':
        from .pane_toggle import open_floating_browser
        open_floating_browser()
        return True
    if action_id == 'save_incremental':
        from soul_tools.save_incremental import save_incremental
        save_incremental()
        return True
    if action_id == 'project_vars':
        from soul_tools.project_vars_ui import show
        show()
        return True
    if action_id == 'relink_files':
        from soul_pipeline.dialog import show
        show('relink')
        return True
    if action_id == 'collect_files':
        from soul_pipeline.dialog import show
        show('collect')
        return True
    return False


# ---------------------------------------------------------------------------
# Lazy Qt integration & live QShortcut management
# ---------------------------------------------------------------------------

def _import_qt():
    try:
        from PySide6.QtCore import Qt, QEvent, QTimer, Signal
        from PySide6.QtGui import QKeySequence, QShortcut
        from PySide6.QtWidgets import (
            QApplication, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
            QVBoxLayout, QWidget,
        )
        pyside6 = True
    except ImportError:
        from PySide2.QtCore import Qt, QEvent, QTimer, Signal
        from PySide2.QtGui import QKeySequence
        from PySide2.QtWidgets import (
            QApplication, QHBoxLayout, QLabel, QPushButton, QShortcut,
            QSizePolicy, QVBoxLayout, QWidget,
        )
        pyside6 = False
    return {
        'pyside6': pyside6,
        'Qt': Qt,
        'QEvent': QEvent,
        'QTimer': QTimer,
        'Signal': Signal,
        'QKeySequence': QKeySequence,
        'QShortcut': QShortcut,
        'QApplication': QApplication,
        'QHBoxLayout': QHBoxLayout,
        'QLabel': QLabel,
        'QPushButton': QPushButton,
        'QSizePolicy': QSizePolicy,
        'QVBoxLayout': QVBoxLayout,
        'QWidget': QWidget,
    }


_MANAGER = None
_STARTUP_RETRY_COUNT = 0
_MAX_STARTUP_RETRIES = 20


def _houdini_main_window():
    try:
        import hou
        if not hou.isUIAvailable():
            return None
        return hou.qt.mainWindow()
    except Exception:
        return None


class ShortcutManager:
    """Owns live application-wide QShortcuts bound to Houdini's main window."""

    def __init__(self):
        self._shortcuts: list = []
        self._bindings: Dict[str, List[str]] = default_shortcuts()
        self._suspended: bool = False

    def clear(self) -> None:
        for sc in self._shortcuts:
            try:
                sc.setEnabled(False)
                sc.deleteLater()
            except Exception:
                pass
        self._shortcuts.clear()

    def apply(self, bindings: Optional[dict], parent=None) -> bool:
        self._bindings = normalize_bindings(bindings)
        self.clear()
        host = parent or _houdini_main_window()
        if host is None:
            return False
        qt = _import_qt()
        Qt = qt['Qt']
        QKeySequence = qt['QKeySequence']
        QShortcut = qt['QShortcut']
        ctx = Qt.ShortcutContext.ApplicationShortcut if qt['pyside6'] else Qt.ApplicationShortcut
        for action in SHORTCUT_ACTIONS:
            for combo in self._bindings.get(action.id, ()):
                seq = QKeySequence(combo)
                if seq.isEmpty():
                    continue
                sc = QShortcut(seq, host)
                sc.setContext(ctx)
                sc.setEnabled(not self._suspended)
                sc.activated.connect(lambda aid=action.id: run_action(aid))
                self._shortcuts.append(sc)
        return True

    def suspend(self) -> None:
        self._suspended = True
        for sc in self._shortcuts:
            try:
                sc.setEnabled(False)
            except Exception:
                pass

    def resume(self) -> None:
        self._suspended = False
        for sc in self._shortcuts:
            try:
                sc.setEnabled(True)
            except Exception:
                pass


def get_shortcut_manager() -> ShortcutManager:
    global _MANAGER
    try:
        import hou
        mgr = getattr(hou.session, '_soul_shortcut_manager', None)
        if mgr is not None:
            _MANAGER = mgr
            return mgr
    except Exception:
        pass
    if _MANAGER is None:
        _MANAGER = ShortcutManager()
    try:
        import hou
        hou.session._soul_shortcut_manager = _MANAGER
    except Exception:
        pass
    return _MANAGER


def apply_shortcuts(bindings: Optional[dict], parent=None) -> bool:
    return get_shortcut_manager().apply(bindings, parent=parent)


def suspend_shortcuts() -> None:
    get_shortcut_manager().suspend()


def resume_shortcuts() -> None:
    get_shortcut_manager().resume()


def install_startup_shortcuts() -> None:
    """Install shortcuts at Houdini startup, retrying briefly until mainWindow exists."""
    global _STARTUP_RETRY_COUNT
    try:
        import hou
        if not hou.isUIAvailable():
            return
    except Exception:
        return

    bindings = load_shortcuts_from_config()
    if apply_shortcuts(bindings):
        _STARTUP_RETRY_COUNT = 0
        return

    if _STARTUP_RETRY_COUNT >= _MAX_STARTUP_RETRIES:
        return
    _STARTUP_RETRY_COUNT += 1
    try:
        qt = _import_qt()
        qt['QTimer'].singleShot(500, install_startup_shortcuts)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Preferences UI widgets (constructed lazily inside Houdini/Qt)
# ---------------------------------------------------------------------------

def _key_event_to_combo(ev) -> str:
    qt = _import_qt()
    Qt = qt['Qt']
    QKeySequence = qt['QKeySequence']
    key = ev.key()
    modifier_keys = {
        Qt.Key.Key_Control if qt['pyside6'] else Qt.Key_Control,
        Qt.Key.Key_Shift if qt['pyside6'] else Qt.Key_Shift,
        Qt.Key.Key_Alt if qt['pyside6'] else Qt.Key_Alt,
        Qt.Key.Key_AltGr if qt['pyside6'] else Qt.Key_AltGr,
        Qt.Key.Key_Meta if qt['pyside6'] else Qt.Key_Meta,
        Qt.Key.Key_Super_L if qt['pyside6'] else Qt.Key_Super_L,
        Qt.Key.Key_Super_R if qt['pyside6'] else Qt.Key_Super_R,
    }
    if key in modifier_keys or key == 0:
        return ''
    key_unknown = Qt.Key.Key_unknown if qt['pyside6'] else Qt.Key_unknown
    if key == key_unknown:
        return ''

    mods = ev.modifiers()
    ctrl_mod = Qt.KeyboardModifier.ControlModifier if qt['pyside6'] else Qt.ControlModifier
    alt_mod = Qt.KeyboardModifier.AltModifier if qt['pyside6'] else Qt.AltModifier
    shift_mod = Qt.KeyboardModifier.ShiftModifier if qt['pyside6'] else Qt.ShiftModifier
    meta_mod = Qt.KeyboardModifier.MetaModifier if qt['pyside6'] else Qt.MetaModifier

    parts: List[str] = []
    if mods & ctrl_mod:
        parts.append('Ctrl')
    if mods & alt_mod:
        parts.append('Alt')
    if mods & shift_mod:
        parts.append('Shift')
    if mods & meta_mod:
        parts.append('Meta')

    key_val = key.value if hasattr(key, 'value') else int(key)
    portable = QKeySequence.SequenceFormat.PortableText if qt['pyside6'] else QKeySequence.PortableText
    key_name = QKeySequence(key_val).toString(portable)
    if not key_name:
        return ''
    parts.append(key_name)
    return normalize_combo('+'.join(parts))


def make_shortcuts_prefs_section(initial_bindings: Optional[dict], on_changed):
    """Build and return the Shortcuts Preferences widget (PySide6/PySide2)."""
    qt = _import_qt()
    Qt = qt['Qt']
    QEvent = qt['QEvent']
    Signal = qt['Signal']
    QPushButton = qt['QPushButton']
    QLabel = qt['QLabel']
    QHBoxLayout = qt['QHBoxLayout']
    QVBoxLayout = qt['QVBoxLayout']
    QWidget = qt['QWidget']

    from .theme import theme
    from .preferences_layout import _FlowLayout

    _SC_OVR = QEvent.Type.ShortcutOverride if qt['pyside6'] else QEvent.ShortcutOverride
    _KEY_ESC = Qt.Key.Key_Escape if qt['pyside6'] else Qt.Key_Escape
    _NO_MOD = Qt.KeyboardModifier.NoModifier if qt['pyside6'] else Qt.NoModifier
    _HAND = Qt.CursorShape.PointingHandCursor if qt['pyside6'] else Qt.PointingHandCursor

    class KeyCaptureButton(QPushButton):
        combo_captured = Signal(str)

        def __init__(self, parent=None):
            super().__init__('+ Add', parent)
            self._recording = False
            self.setCursor(_HAND)
            self.setToolTip('Click and press a key combination (Esc to cancel)')
            self.setStyleSheet(theme.secondary_btn_style())
            self.clicked.connect(self._toggle_recording)

        def _toggle_recording(self):
            if self._recording:
                self._stop_recording()
            else:
                self._start_recording()

        def _start_recording(self):
            self._recording = True
            suspend_shortcuts()
            self.setText('Press keys… (Esc)')
            self.setStyleSheet(theme.primary_btn_style())
            self.setFocus()

        def _stop_recording(self):
            if not self._recording:
                return
            self._recording = False
            self.setText('+ Add')
            self.setStyleSheet(theme.secondary_btn_style())
            resume_shortcuts()

        def event(self, ev):
            if self._recording and ev.type() == _SC_OVR:
                ev.accept()
                return True
            return super().event(ev)

        def keyPressEvent(self, ev):
            if not self._recording:
                super().keyPressEvent(ev)
                return
            ev.accept()
            if ev.key() == _KEY_ESC and ev.modifiers() == _NO_MOD:
                self._stop_recording()
                return
            combo = _key_event_to_combo(ev)
            if not combo:
                return
            self._stop_recording()
            self.combo_captured.emit(combo)

        def focusOutEvent(self, ev):
            self._stop_recording()
            super().focusOutEvent(ev)

    class ShortcutsPrefsSection(QWidget):
        bindings_changed = Signal(dict)

        def __init__(self, bindings: Optional[dict], parent=None):
            super().__init__(parent)
            self._bindings = normalize_bindings(bindings)
            self._row_widgets = {}

            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(theme.prefs_row_gap)

            for action in SHORTCUT_ACTIONS:
                row_box = QWidget(self)
                row_lay = QVBoxLayout(row_box)
                row_lay.setContentsMargins(0, 0, 0, 0)
                row_lay.setSpacing(theme.gap_xs)

                top_line = QHBoxLayout()
                top_line.setContentsMargins(0, 0, 0, 0)
                top_line.setSpacing(theme.gap_md)

                lbl = QLabel(action.label, row_box)
                lbl.setToolTip(action.description)
                lbl.setMinimumWidth(190)

                chips_host = QWidget(row_box)
                chips_flow = _FlowLayout(chips_host, theme.gap_xs)

                add_btn = KeyCaptureButton(row_box)
                add_btn.combo_captured.connect(
                    lambda combo, aid=action.id: self._add_combo(aid, combo))

                reset_btn = QPushButton('Reset', row_box)
                reset_btn.setToolTip(f'Reset "{action.label}" to default')
                reset_btn.setStyleSheet(theme.secondary_btn_style())
                reset_btn.clicked.connect(
                    lambda _checked=False, aid=action.id: self._reset_action(aid))

                top_line.addWidget(lbl)
                top_line.addWidget(chips_host, 1)
                top_line.addWidget(add_btn)
                top_line.addWidget(reset_btn)
                row_lay.addLayout(top_line)

                warn_lbl = QLabel('', row_box)
                warn_lbl.setStyleSheet(f'color: {theme.status_warning}; font-size: small;')
                warn_lbl.setWordWrap(True)
                warn_lbl.hide()
                row_lay.addWidget(warn_lbl)

                root.addWidget(row_box)
                self._row_widgets[action.id] = {
                    'chips_host': chips_host,
                    'chips_flow': chips_flow,
                    'reset_btn': reset_btn,
                    'warn_lbl': warn_lbl,
                }

            footer = QHBoxLayout()
            footer.setContentsMargins(0, theme.gap_xs, 0, 0)
            footer.setSpacing(theme.gap_md)
            note = QLabel(
                'Multiple key combinations are supported per action. '
                'Defaults avoid Houdini and SoulShot (Alt+Q/W/E).',
                self,
            )
            note.setStyleSheet(theme.secondary_label_style())
            note.setWordWrap(True)

            self._reset_all_btn = QPushButton('Reset All to Default', self)
            self._reset_all_btn.setStyleSheet(theme.secondary_btn_style())
            self._reset_all_btn.clicked.connect(self._reset_all)

            footer.addWidget(note, 1)
            footer.addWidget(self._reset_all_btn)
            root.addLayout(footer)

            self._refresh_ui()

        def set_bindings(self, bindings: Optional[dict]) -> None:
            self._bindings = normalize_bindings(bindings)
            self._refresh_ui()

        def _commit(self) -> None:
            self._refresh_ui()
            self.bindings_changed.emit(dict(self._bindings))

        def _add_combo(self, action_id: str, combo: str) -> None:
            norm = normalize_combo(combo)
            if not norm:
                return
            combos = list(self._bindings.get(action_id, ()))
            if norm not in combos:
                combos.append(norm)
                self._bindings[action_id] = combos
                self._commit()

        def _remove_combo(self, action_id: str, combo: str) -> None:
            combos = [c for c in self._bindings.get(action_id, ()) if c != combo]
            self._bindings[action_id] = combos
            self._commit()

        def _reset_action(self, action_id: str) -> None:
            action = _ACTION_MAP.get(action_id)
            if action is None:
                return
            self._bindings[action_id] = list(action.defaults)
            self._commit()

        def _reset_all(self) -> None:
            self._bindings = default_shortcuts()
            self._commit()

        def _refresh_ui(self) -> None:
            conflicts = detect_conflicts(self._bindings)
            defaults = default_shortcuts()
            any_non_default = False
            fh = self.fontMetrics().height()
            chip_css = theme.chip_style(fh)

            for action in SHORTCUT_ACTIONS:
                info = self._row_widgets[action.id]
                flow = info['chips_flow']
                host = info['chips_host']
                while flow.count():
                    item = flow.takeAt(0)
                    if item and item.widget():
                        item.widget().deleteLater()

                combos = self._bindings.get(action.id, ())
                if combos:
                    for combo in combos:
                        chip = QPushButton(f'{combo}  ×', host)
                        chip.setCursor(_HAND)
                        chip.setToolTip(f'Click to remove "{combo}"')
                        chip.setStyleSheet(chip_css)
                        chip.clicked.connect(
                            lambda _checked=False, aid=action.id, c=combo:
                                self._remove_combo(aid, c))
                        flow.addWidget(chip)
                else:
                    empty = QLabel('Unbound', host)
                    empty.setStyleSheet(theme.secondary_label_style())
                    flow.addWidget(empty)

                is_default = list(combos) == defaults[action.id]
                info['reset_btn'].setEnabled(not is_default)
                if not is_default:
                    any_non_default = True

                warns = conflicts.get(action.id)
                if warns:
                    info['warn_lbl'].setText('Warning: ' + '; '.join(warns))
                    info['warn_lbl'].show()
                else:
                    info['warn_lbl'].hide()

            self._reset_all_btn.setEnabled(any_non_default)

    section = ShortcutsPrefsSection(initial_bindings)
    if on_changed is not None:
        section.bindings_changed.connect(on_changed)
    return section

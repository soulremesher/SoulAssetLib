"""Custom shortcut registry, QApplication event-filter dispatcher, and Preferences UI."""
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
    default: str


# Default bindings sit comfortably under the left hand below SoulShot's Alt+Q/W/E.
SHORTCUT_ACTIONS: Tuple[ShortcutAction, ...] = (
    ShortcutAction(
        id='quick_search',
        label='Quick Search Assets',
        description='Open an FX-Console-style asset search palette at the cursor to place assets directly into the network.',
        default='Alt+S',
    ),
    ShortcutAction(
        id='toggle_panel',
        label='Toggle Asset Browser Tab',
        description='Flip between SoulAssetLib and the tab you had open previously (e.g. Parameter Interface).',
        default='Alt+A',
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
    'backtab': 'Tab',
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


def default_shortcuts() -> Dict[str, str]:
    """Return a fresh dict of default shortcut strings keyed by action id."""
    return {action.id: action.default for action in SHORTCUT_ACTIONS}


def normalize_combo(combo: str) -> str:
    """Canonicalize a shortcut string like 'shift + ctrl + space' -> 'Ctrl+Shift+Space'."""
    if not isinstance(combo, str):
        return ''
    text = combo.strip()
    if not text:
        return ''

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


def normalize_bindings(raw: Optional[dict]) -> Dict[str, str]:
    """Merge user-saved shortcut dict with defaults (supporting legacy list values)."""
    defaults = default_shortcuts()
    if not isinstance(raw, dict):
        return defaults

    out: Dict[str, str] = {}
    for action in SHORTCUT_ACTIONS:
        if action.id not in raw:
            out[action.id] = defaults[action.id]
            continue
        val = raw[action.id]
        if isinstance(val, (list, tuple)):
            first = next((normalize_combo(item) for item in val if normalize_combo(item)), '')
            out[action.id] = first
        elif isinstance(val, str):
            out[action.id] = normalize_combo(val)
        else:
            out[action.id] = defaults[action.id]
    return out


def detect_conflicts(bindings: Dict[str, str]) -> Dict[str, List[str]]:
    """Return human-readable conflict warnings keyed by action_id."""
    warnings: Dict[str, List[str]] = {}
    owners: Dict[str, List[str]] = {}
    for action in SHORTCUT_ACTIONS:
        norm = normalize_combo(bindings.get(action.id, ''))
        if norm:
            owners.setdefault(norm, []).append(action.id)

    for action in SHORTCUT_ACTIONS:
        norm = normalize_combo(bindings.get(action.id, ''))
        if not norm:
            continue
        action_warnings: List[str] = []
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


def load_shortcuts_from_config(config_path: Optional[str] = None) -> Dict[str, str]:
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
        toggle_asset_browser(focus_search=False)
        return True
    return False


# ---------------------------------------------------------------------------
# Lazy Qt integration & QApplication event-filter shortcut manager
# ---------------------------------------------------------------------------

_QT_CACHE = None


def _enum_int(val) -> int:
    return int(val.value) if hasattr(val, 'value') else int(val)


def _import_qt():
    global _QT_CACHE
    if _QT_CACHE is not None:
        return _QT_CACHE
    try:
        from PySide6.QtCore import Qt, QEvent, QObject, QTimer, Signal
        from PySide6.QtGui import QKeySequence
        from PySide6.QtWidgets import (
            QAbstractSpinBox, QApplication, QComboBox, QHBoxLayout, QLabel,
            QLineEdit, QPlainTextEdit, QPushButton, QTextEdit, QVBoxLayout, QWidget,
        )
        pyside6 = True
    except ImportError:
        from PySide2.QtCore import Qt, QEvent, QObject, QTimer, Signal
        from PySide2.QtGui import QKeySequence
        from PySide2.QtWidgets import (
            QAbstractSpinBox, QApplication, QComboBox, QHBoxLayout, QLabel,
            QLineEdit, QPlainTextEdit, QPushButton, QTextEdit, QVBoxLayout, QWidget,
        )
        pyside6 = False

    ctrl_mod = Qt.KeyboardModifier.ControlModifier if pyside6 else Qt.ControlModifier
    alt_mod = Qt.KeyboardModifier.AltModifier if pyside6 else Qt.AltModifier
    shift_mod = Qt.KeyboardModifier.ShiftModifier if pyside6 else Qt.ShiftModifier
    meta_mod = Qt.KeyboardModifier.MetaModifier if pyside6 else Qt.MetaModifier

    modifier_keys = frozenset((
        _enum_int(Qt.Key.Key_Control if pyside6 else Qt.Key_Control),
        _enum_int(Qt.Key.Key_Shift if pyside6 else Qt.Key_Shift),
        _enum_int(Qt.Key.Key_Alt if pyside6 else Qt.Key_Alt),
        _enum_int(Qt.Key.Key_AltGr if pyside6 else Qt.Key_AltGr),
        _enum_int(Qt.Key.Key_Meta if pyside6 else Qt.Key_Meta),
        _enum_int(Qt.Key.Key_Super_L if pyside6 else Qt.Key_Super_L),
        _enum_int(Qt.Key.Key_Super_R if pyside6 else Qt.Key_Super_R),
    ))

    _QT_CACHE = {
        'pyside6': pyside6,
        'Qt': Qt,
        'QEvent': QEvent,
        'QObject': QObject,
        'QTimer': QTimer,
        'Signal': Signal,
        'QKeySequence': QKeySequence,
        'QAbstractSpinBox': QAbstractSpinBox,
        'QApplication': QApplication,
        'QComboBox': QComboBox,
        'QHBoxLayout': QHBoxLayout,
        'QLabel': QLabel,
        'QLineEdit': QLineEdit,
        'QPlainTextEdit': QPlainTextEdit,
        'QPushButton': QPushButton,
        'QTextEdit': QTextEdit,
        'QVBoxLayout': QVBoxLayout,
        'QWidget': QWidget,
        'ctrl_bit': _enum_int(ctrl_mod),
        'alt_bit': _enum_int(alt_mod),
        'shift_bit': _enum_int(shift_mod),
        'meta_bit': _enum_int(meta_mod),
        'relevant_mods': _enum_int(ctrl_mod) | _enum_int(alt_mod) | _enum_int(shift_mod) | _enum_int(meta_mod),
        'modifier_keys': modifier_keys,
        'key_unknown': _enum_int(Qt.Key.Key_unknown if pyside6 else Qt.Key_unknown),
        'key_tab': _enum_int(Qt.Key.Key_Tab if pyside6 else Qt.Key_Tab),
        'key_backtab': _enum_int(Qt.Key.Key_Backtab if pyside6 else Qt.Key_Backtab),
        'key_return': _enum_int(Qt.Key.Key_Return if pyside6 else Qt.Key_Return),
        'key_enter': _enum_int(Qt.Key.Key_Enter if pyside6 else Qt.Key_Enter),
        'portable_fmt': QKeySequence.SequenceFormat.PortableText if pyside6 else QKeySequence.PortableText,
    }
    return _QT_CACHE


def _is_qt_valid(obj) -> bool:
    if obj is None:
        return False
    try:
        from shiboken6 import isValid
        return bool(isValid(obj))
    except ImportError:
        try:
            from shiboken2 import isValid
            return bool(isValid(obj))
        except ImportError:
            return True


def _key_event_to_combo(ev, qt=None) -> str:
    if qt is None:
        qt = _import_qt()
    key_int = _enum_int(ev.key())
    if key_int == 0 or key_int == qt['key_unknown'] or key_int in qt['modifier_keys']:
        return ''

    mods_int = _enum_int(ev.modifiers())
    parts: List[str] = []
    if mods_int & qt['ctrl_bit']:
        parts.append('Ctrl')
    if mods_int & qt['alt_bit']:
        parts.append('Alt')
    if mods_int & qt['shift_bit']:
        parts.append('Shift')
    if mods_int & qt['meta_bit']:
        parts.append('Meta')

    key_name = qt['QKeySequence'](key_int).toString(qt['portable_fmt'])
    if not key_name:
        return ''
    parts.append(key_name)
    return normalize_combo('+'.join(parts))


def _combo_allowed_in_text_input(combo: str) -> bool:
    """Modifier shortcuts (Ctrl/Alt/Meta) and F-keys work globally; plain keys don't hijack typing."""
    if any(mod in combo for mod in ('Ctrl+', 'Alt+', 'Meta+')):
        return True
    base = combo.split('+')[-1]
    return base.startswith('F') and base[1:].isdigit()


def _parse_combo_to_qt_keys(combo: str, qt: dict) -> Tuple[int, List[int]]:
    """Compile a canonical combo string into (mods_bitmask, [qt_key_ints]) for O(1) dispatch."""
    if not combo:
        return 0, []

    if combo == '+':
        parts = ['+']
    elif combo.endswith('++'):
        parts = [p for p in combo[:-2].split('+') if p] + ['+']
    else:
        parts = [p for p in combo.split('+') if p]

    mods_int = 0
    key_token = ''
    mod_bits = {
        'Ctrl': qt['ctrl_bit'],
        'Alt': qt['alt_bit'],
        'Shift': qt['shift_bit'],
        'Meta': qt['meta_bit'],
    }
    for tok in parts:
        bit = mod_bits.get(tok)
        if bit is not None:
            mods_int |= bit
        else:
            key_token = tok

    if not key_token:
        return 0, []

    QKeySequence = qt['QKeySequence']
    seq = QKeySequence(key_token)
    if seq.count() != 1:
        return mods_int, []

    first = seq[0]
    if hasattr(first, 'key'):
        # PySide6 QKeyCombination
        key_int = _enum_int(first.key())
    else:
        # PySide2 int (strip Qt modifier bits in top byte)
        key_int = int(first) & ~0xFE000000

    if not key_int or key_int == qt['key_unknown']:
        return mods_int, []

    keys = [key_int]
    if key_int == qt['key_tab'] and (mods_int & qt['shift_bit']):
        keys.append(qt['key_backtab'])
    elif key_int == qt['key_return']:
        keys.append(qt['key_enter'])
    return mods_int, keys


def _compile_qt_combo_map(
    combo_to_action: Dict[str, str],
    qt: dict,
) -> Tuple[Dict[Tuple[int, int], Tuple[str, str, bool]], frozenset, Dict[str, Tuple[str, bool]]]:
    fast_lookup: Dict[Tuple[int, int], Tuple[str, str, bool]] = {}
    watched_keys = set()
    unmapped: Dict[str, Tuple[str, bool]] = {}
    for combo, action_id in combo_to_action.items():
        allow_in_text = _combo_allowed_in_text_input(combo)
        mods_int, keys = _parse_combo_to_qt_keys(combo, qt)
        if keys:
            for k in keys:
                fast_lookup[(mods_int, k)] = (action_id, combo, allow_in_text)
                watched_keys.add(k)
        else:
            unmapped[combo] = (action_id, allow_in_text)
    return fast_lookup, frozenset(watched_keys), unmapped


_MANAGER = None
_STARTUP_RETRY_COUNT = 0
_MAX_STARTUP_RETRIES = 20


class ShortcutManager:
    """Owns an application-wide QObject event filter installed on QApplication."""

    def __init__(self):
        self._bindings: Dict[str, str] = default_shortcuts()
        self._combo_to_action: Dict[str, str] = {}
        self._fast_lookup: Dict[Tuple[int, int], Tuple[str, str, bool]] = {}
        self._watched_keys: frozenset = frozenset()
        self._unmapped_combos: Dict[str, Tuple[str, bool]] = {}
        self._suspend_count: int = 0
        self._filter = None
        self._app = None
        self._qt = None
        self._pending = set()
        self._rebuild_map()

    @property
    def _suspended(self) -> bool:
        return self._suspend_count > 0

    @_suspended.setter
    def _suspended(self, value: bool) -> None:
        self._suspend_count = 1 if value else 0

    def _rebuild_map(self) -> None:
        self._combo_to_action = {
            combo: action.id
            for action in SHORTCUT_ACTIONS
            if (combo := normalize_combo(self._bindings.get(action.id, '')))
        }
        if self._qt is not None:
            self._fast_lookup, self._watched_keys, self._unmapped_combos = _compile_qt_combo_map(
                self._combo_to_action, self._qt
            )
        else:
            self._fast_lookup = {}
            self._watched_keys = frozenset()
            self._unmapped_combos = {}

    def _remove_filter(self) -> None:
        if self._app is not None and _is_qt_valid(self._filter):
            try:
                self._app.removeEventFilter(self._filter)
            except Exception:
                pass
        try:
            import hou
            old = getattr(hou.session, '_soul_shortcut_filter', None)
            if old is not None and old is not self._filter and self._app is not None and _is_qt_valid(old):
                self._app.removeEventFilter(old)
            hou.session._soul_shortcut_filter = None
        except Exception:
            pass
        self._filter = None

    def _ensure_filter(self, app=None) -> bool:
        qt = _import_qt()
        self._qt = qt
        self._fast_lookup, self._watched_keys, self._unmapped_combos = _compile_qt_combo_map(
            self._combo_to_action, qt
        )
        target_app = app or qt['QApplication'].instance()
        if target_app is None:
            return False
        if self._app is target_app and _is_qt_valid(self._filter):
            return True

        self._remove_filter()
        QObject = qt['QObject']
        QEvent = qt['QEvent']
        QTimer = qt['QTimer']
        _SC_OVR = QEvent.Type.ShortcutOverride if qt['pyside6'] else QEvent.ShortcutOverride
        _KEY_PRESS = QEvent.Type.KeyPress if qt['pyside6'] else QEvent.KeyPress
        _RELEVANT_MODS = qt['relevant_mods']
        _INPUT_TYPES = (
            qt['QLineEdit'],
            qt['QTextEdit'],
            qt['QPlainTextEdit'],
            qt['QAbstractSpinBox'],
            qt['QComboBox'],
        )
        manager = self

        class _ShortcutEventFilter(QObject):
            def eventFilter(self, receiver, event):
                etype = event.type()
                if etype != _KEY_PRESS and etype != _SC_OVR:
                    return False
                if manager._suspend_count > 0 or not manager._combo_to_action:
                    return False

                key_int = _enum_int(event.key())
                hit = None
                if key_int in manager._watched_keys:
                    mod_bits = _enum_int(event.modifiers()) & _RELEVANT_MODS
                    hit = manager._fast_lookup.get((mod_bits, key_int))
                elif manager._unmapped_combos:
                    combo = _key_event_to_combo(event, qt)
                    if combo:
                        entry = manager._unmapped_combos.get(combo)
                        if entry is not None:
                            hit = (entry[0], combo, entry[1])

                if hit is None:
                    return False

                action_id, _combo, allow_in_text = hit

                if target_app.activeModalWidget() is not None:
                    return False
                popup = target_app.activePopupWidget()
                if popup is not None and popup.objectName() != 'SoulQuickSearchPopup':
                    return False

                if not allow_in_text:
                    w = target_app.focusWidget()
                    while w is not None:
                        if isinstance(w, _INPUT_TYPES):
                            return False
                        w = w.parentWidget()

                event.accept()
                if etype == _KEY_PRESS and not event.isAutoRepeat():
                    if action_id not in manager._pending:
                        manager._pending.add(action_id)
                        QTimer.singleShot(0, lambda aid=action_id: manager._dispatch(aid))
                return True

        self._app = target_app
        self._filter = _ShortcutEventFilter(target_app)
        target_app.installEventFilter(self._filter)
        try:
            import hou
            hou.session._soul_shortcut_filter = self._filter
        except Exception:
            pass
        return True

    def _dispatch(self, action_id: str) -> None:
        try:
            run_action(action_id)
        finally:
            self._pending.discard(action_id)

    def clear(self) -> None:
        self._combo_to_action.clear()
        self._fast_lookup.clear()
        self._watched_keys = frozenset()
        self._unmapped_combos.clear()
        self._remove_filter()

    def apply(self, bindings: Optional[dict], app=None) -> bool:
        self._bindings = normalize_bindings(bindings)
        self._rebuild_map()
        if not self._combo_to_action:
            return True
        return self._ensure_filter(app=app)

    def suspend(self) -> None:
        self._suspend_count += 1

    def resume(self) -> None:
        if self._suspend_count > 0:
            self._suspend_count -= 1


def get_shortcut_manager() -> ShortcutManager:
    global _MANAGER
    try:
        import hou
        mgr = getattr(hou.session, '_soul_shortcut_manager', None)
        if mgr is not None and hasattr(mgr, '_ensure_filter'):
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


def apply_shortcuts(bindings: Optional[dict], app=None) -> bool:
    return get_shortcut_manager().apply(bindings, app=app)


def suspend_shortcuts() -> None:
    get_shortcut_manager().suspend()


def resume_shortcuts() -> None:
    get_shortcut_manager().resume()


def install_startup_shortcuts() -> None:
    """Install shortcuts at Houdini startup, retrying briefly until QApplication is ready."""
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

    _SC_OVR = QEvent.Type.ShortcutOverride if qt['pyside6'] else QEvent.ShortcutOverride
    _KEY_ESC = Qt.Key.Key_Escape if qt['pyside6'] else Qt.Key_Escape
    _KEY_BS = Qt.Key.Key_Backspace if qt['pyside6'] else Qt.Key_Backspace
    _KEY_DEL = Qt.Key.Key_Delete if qt['pyside6'] else Qt.Key_Delete
    _NO_MOD = Qt.KeyboardModifier.NoModifier if qt['pyside6'] else Qt.NoModifier
    _HAND = Qt.CursorShape.PointingHandCursor if qt['pyside6'] else Qt.PointingHandCursor

    class ShortcutCaptureButton(QPushButton):
        combo_captured = Signal(str)

        def __init__(self, combo: str = '', parent=None):
            super().__init__(parent)
            self._combo = normalize_combo(combo)
            self._recording = False
            self.setCursor(_HAND)
            self.setMinimumWidth(160)
            self.setToolTip(
                'Click and press a new key combination (Esc to cancel, Backspace/Delete to clear)'
            )
            self.clicked.connect(self._toggle_recording)
            self._sync_visual()

        def set_combo(self, combo: str) -> None:
            self._combo = normalize_combo(combo)
            if not self._recording:
                self._sync_visual()

        def _sync_visual(self) -> None:
            if self._recording:
                self.setText('Press shortcut… (Esc)')
                self.setStyleSheet(theme.primary_btn_style())
            else:
                self.setText(self._combo if self._combo else 'None (Click to bind)')
                self.setStyleSheet(theme.secondary_btn_style())

        def _toggle_recording(self) -> None:
            if self._recording:
                self._stop_recording()
            else:
                self._start_recording()

        def _start_recording(self) -> None:
            if self._recording:
                return
            self._recording = True
            suspend_shortcuts()
            self._sync_visual()
            self.setFocus()

        def _stop_recording(self) -> None:
            if not self._recording:
                return
            self._recording = False
            self._sync_visual()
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
            key = ev.key()
            mods = ev.modifiers()
            if key == _KEY_ESC and mods == _NO_MOD:
                self._stop_recording()
                return
            if key in (_KEY_BS, _KEY_DEL) and mods == _NO_MOD:
                self._combo = ''
                self._stop_recording()
                self.combo_captured.emit('')
                return
            combo = _key_event_to_combo(ev, qt)
            if not combo:
                return
            self._combo = combo
            self._stop_recording()
            self.combo_captured.emit(combo)

        def focusOutEvent(self, ev):
            self._stop_recording()
            super().focusOutEvent(ev)

        def hideEvent(self, ev):
            self._stop_recording()
            super().hideEvent(ev)

        def closeEvent(self, ev):
            self._stop_recording()
            super().closeEvent(ev)

    class ShortcutsPrefsSection(QWidget):
        bindings_changed = Signal(dict)

        def __init__(self, bindings: Optional[dict], parent=None):
            super().__init__(parent)
            self._bindings = normalize_bindings(bindings)
            self._rows = {}

            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(theme.prefs_row_gap)

            for action in SHORTCUT_ACTIONS:
                row_box = QWidget(self)
                row_lay = QVBoxLayout(row_box)
                row_lay.setContentsMargins(0, 0, 0, 0)
                row_lay.setSpacing(theme.gap_xs)

                line = QHBoxLayout()
                line.setContentsMargins(0, 0, 0, 0)
                line.setSpacing(theme.gap_md)

                lbl = QLabel(action.label, row_box)
                lbl.setToolTip(action.description)
                lbl.setMinimumWidth(185)

                capture_btn = ShortcutCaptureButton(self._bindings.get(action.id, ''), row_box)
                capture_btn.combo_captured.connect(
                    lambda combo, aid=action.id: self._set_combo(aid, combo)
                )

                reset_btn = QPushButton('Reset', row_box)
                reset_btn.setCursor(_HAND)
                reset_btn.setToolTip(f'Reset "{action.label}" to default ({action.default})')
                reset_btn.clicked.connect(
                    lambda _checked=False, aid=action.id: self._reset_action(aid)
                )

                line.addWidget(lbl)
                line.addWidget(capture_btn, 1)
                line.addWidget(reset_btn)
                row_lay.addLayout(line)

                warn_lbl = QLabel('', row_box)
                warn_lbl.setWordWrap(True)
                warn_lbl.hide()
                row_lay.addWidget(warn_lbl)

                root.addWidget(row_box)
                self._rows[action.id] = {
                    'capture_btn': capture_btn,
                    'reset_btn': reset_btn,
                    'warn_lbl': warn_lbl,
                }

            self._refresh_ui()

        def set_bindings(self, bindings: Optional[dict]) -> None:
            self._bindings = normalize_bindings(bindings)
            self._refresh_ui()

        def _commit(self) -> None:
            self._refresh_ui()
            self.bindings_changed.emit(dict(self._bindings))

        def _set_combo(self, action_id: str, combo: str) -> None:
            self._bindings[action_id] = normalize_combo(combo)
            self._commit()

        def _reset_action(self, action_id: str) -> None:
            action = _ACTION_MAP.get(action_id)
            if action is None:
                return
            self._bindings[action_id] = action.default
            self._commit()

        def _refresh_ui(self) -> None:
            conflicts = detect_conflicts(self._bindings)
            btn_css = theme.secondary_btn_style()
            warn_css = f'color: {theme.status_warning}; font-size: small;'
            for action in SHORTCUT_ACTIONS:
                row = self._rows[action.id]
                combo = self._bindings.get(action.id, '')
                row['capture_btn'].set_combo(combo)
                row['reset_btn'].setStyleSheet(btn_css)
                row['reset_btn'].setEnabled(combo != action.default)
                warns = conflicts.get(action.id)
                if warns:
                    row['warn_lbl'].setStyleSheet(warn_css)
                    row['warn_lbl'].setText('Warning: ' + '; '.join(warns))
                    row['warn_lbl'].show()
                else:
                    row['warn_lbl'].hide()

    section = ShortcutsPrefsSection(initial_bindings)
    if on_changed is not None:
        section.bindings_changed.connect(on_changed)
    return section

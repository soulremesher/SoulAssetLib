"""DropService — the persistent app-level dispatcher for external file drops.

Installed on QApplication while at least one consumer is registered. On a uri-list
drag it builds a DropContext, asks consumers to claim it, and (if claimed) consumes
the event so Houdini's default / third-party handlers never see it. The actual
import runs in consumer.accept() on the Drop event.

The singleton lives on hou.session so a module hot-reload reuses the already-installed
filter instead of leaking a second one (module-level singletons don't survive reload).
"""
try:
    from PySide6.QtCore import QObject, QEvent, Qt
    from PySide6.QtGui import QCursor, QGuiApplication
    from PySide6.QtWidgets import QApplication
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtCore import QObject, QEvent, Qt
    from PySide2.QtGui import QCursor, QGuiApplication
    from PySide2.QtWidgets import QApplication
    _PYSIDE6 = False

import json
import os

from .context import DropContext, network_editor_at_screen


def _settings_path():
    try:
        import hou
        base = hou.homeHoudiniDirectory()
    except Exception:
        base = os.path.expanduser('~')
    return os.path.join(base, 'soulassetlib', 'soul_dragdrop.json')


_ENABLED_CACHE = None


def _load_enabled(refresh: bool = False):
    global _ENABLED_CACHE
    if _ENABLED_CACHE is not None and not refresh:
        return _ENABLED_CACHE
    try:
        with open(_settings_path(), 'r', encoding='utf-8') as f:
            val = bool(json.load(f).get('external_drops_enabled', True))
    except Exception:
        val = True
    _ENABLED_CACHE = val
    return val


def _save_enabled(value):
    global _ENABLED_CACHE
    _ENABLED_CACHE = bool(value)
    path = _settings_path()
    data = {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            stored = json.load(f)
        if isinstance(stored, dict):
            data = stored
    except Exception:
        pass
    data['external_drops_enabled'] = bool(value)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)   # atomic — a crashed write can't truncate the live file
    except Exception:
        pass

_EVT_DRAG_ENTER = QEvent.Type.DragEnter if _PYSIDE6 else QEvent.DragEnter
_EVT_DRAG_MOVE  = QEvent.Type.DragMove  if _PYSIDE6 else QEvent.DragMove
_EVT_DRAG_LEAVE = QEvent.Type.DragLeave if _PYSIDE6 else QEvent.DragLeave
_EVT_DROP       = QEvent.Type.Drop      if _PYSIDE6 else QEvent.Drop
_DRAG_EVENTS = frozenset((_EVT_DRAG_ENTER, _EVT_DRAG_MOVE, _EVT_DROP))
_WT_POPUP   = Qt.WindowType.Popup   if _PYSIDE6 else Qt.Popup
_WT_TOOLTIP = Qt.WindowType.ToolTip if _PYSIDE6 else Qt.ToolTip
_SKIP_WINDOW_TYPES = frozenset((_WT_POPUP, _WT_TOOLTIP))


class DropService(QObject):

    def __init__(self):
        super().__init__()
        self._consumers = []
        self._installed = False
        self._signals_connected = False
        self._drop_handled = False
        self._filtered_windows = []

    def register(self, consumer):
        if consumer not in self._consumers:
            self._consumers.append(consumer)
        self._ensure_installed()

    def unregister(self, consumer):
        try:
            self._consumers.remove(consumer)
        except ValueError:
            pass
        if not self._consumers:
            self._remove()

    def _sync_window_filters(self, *_args):
        if not self._installed:
            return
        try:
            windows = [
                w for w in QGuiApplication.allWindows()
                if w.type() not in _SKIP_WINDOW_TYPES
            ]
        except Exception:
            windows = []
        wanted_ids = {id(w): w for w in windows}
        kept = []
        for w in self._filtered_windows:
            try:
                if id(w) in wanted_ids:
                    kept.append(w)
                else:
                    w.removeEventFilter(self)
            except RuntimeError:
                pass
        kept_ids = {id(w) for w in kept}
        for w in windows:
            if id(w) not in kept_ids:
                try:
                    w.removeEventFilter(self)
                    w.installEventFilter(self)
                    kept.append(w)
                except RuntimeError:
                    pass
        self._filtered_windows = kept

    def _ensure_installed(self):
        if self._installed:
            self._sync_window_filters()
            return
        self._installed = True
        self._sync_window_filters()
        if not self._signals_connected:
            app = QApplication.instance()
            if app is not None:
                try:
                    app.focusWindowChanged.connect(self._sync_window_filters)
                    app.applicationStateChanged.connect(self._sync_window_filters)
                    self._signals_connected = True
                except Exception:
                    pass

    def _remove(self):
        self._installed = False
        app = QApplication.instance()
        if app is not None:
            if self._signals_connected:
                try:
                    app.focusWindowChanged.disconnect(self._sync_window_filters)
                except Exception:
                    pass
                try:
                    app.applicationStateChanged.disconnect(self._sync_window_filters)
                except Exception:
                    pass
                self._signals_connected = False
            app.removeEventFilter(self)
        for w in self._filtered_windows:
            try:
                w.removeEventFilter(self)
            except RuntimeError:
                pass
        self._filtered_windows = []

    def eventFilter(self, obj, event):
        try:
            t = event.type()
            if t == _EVT_DRAG_LEAVE:
                self._drop_handled = False
                self._cached_drag_panes = None
                return False
            if t not in _DRAG_EVENTS or not self._consumers:
                return False
            # A new drag always opens with a DragEnter — reset the per-drop guard
            # here (not on a timer) so a consumer.accept() that pumps events (e.g.
            # an error dialog) can't clear it before the paired Drop.
            if t == _EVT_DRAG_ENTER:
                self._drop_handled = False
                self._cached_drag_panes = None
            # Cheap mime check BEFORE touching settings/disk: internal node and
            # parameter drags (no urls) bail here, so the hot DragMove path during
            # those never reads soul_dragdrop.json.
            md = event.mimeData() if hasattr(event, 'mimeData') else None
            if md is None or md.hasFormat('application/x-soul-asset-json') or not md.hasUrls():
                return False
            if not _load_enabled(refresh=(t == _EVT_DRAG_ENTER)):
                return False
            paths = [u.toLocalFile() for u in md.urls() if u.toLocalFile()]
            if not paths:
                return False
            screen_pos = _cursor_xy()
            pane = self._network_editor_at(screen_pos, refresh=(t != _EVT_DRAG_MOVE))
            ctx = DropContext(screen_pos, paths, pane=pane,
                              pane_type='NetworkEditor' if pane is not None else None)
            consumer = self._claiming_consumer(paths, ctx)
            if consumer is None:
                return False
            if t == _EVT_DROP:
                self._cached_drag_panes = None
                # Qt delivers Drop to both the QWindow and its QWidget; handle once
                # (the guard is reset on the next drag's DragEnter, above).
                if self._drop_handled:
                    return True
                self._drop_handled = True
                try:
                    consumer.accept(paths, ctx)
                except Exception as exc:
                    try:
                        from soul_asset_browser import debug_log
                        debug_log.exc('external_drop_accept', error=str(exc))
                    except Exception:
                        pass
                    try:
                        import hou
                        hou.ui.setStatusMessage(
                            f'SoulAssetLib: Drop failed — {exc}',
                            severity=hou.severityType.Warning,
                        )
                    except Exception:
                        pass
            event.acceptProposedAction()
            return True
        except Exception:
            return False

    def _network_editor_at(self, screen_pos, refresh: bool = False):
        if refresh or getattr(self, '_cached_drag_panes', None) is None:
            panes = []
            try:
                import hou
                net_type = hou.paneTabType.NetworkEditor
                for pt in list(hou.ui.floatingPaneTabs()) + list(hou.ui.paneTabs()):
                    try:
                        if pt.type() == net_type and pt.isCurrentTab():
                            g = pt.qtScreenGeometry()
                            if g is not None:
                                panes.append((pt, g.left(), g.top(), g.right(), g.bottom()))
                    except Exception:
                        pass
            except Exception:
                panes = None
            self._cached_drag_panes = panes
        cached = getattr(self, '_cached_drag_panes', None)
        if cached is None:
            return network_editor_at_screen(screen_pos)
        if screen_pos is None:
            return None
        x, y = screen_pos
        for pt, x0, y0, x1, y1 in cached:
            if x0 <= x <= x1 and y0 <= y <= y1:
                return pt
        return None

    def _claiming_consumer(self, paths, ctx):
        for c in self._consumers:
            try:
                if c.claim(paths, ctx):
                    return c
            except Exception:
                continue
        return None


def _cursor_xy():
    try:
        p = QCursor.pos()
        return (p.x(), p.y())
    except Exception:
        return None


def service():
    import hou
    svc = getattr(hou.session, '_soul_dragdrop_service', None)
    if svc is None:
        svc = DropService()
        hou.session._soul_dragdrop_service = svc
    return svc

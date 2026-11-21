"""
Soul Asset Browser — inbound drop interceptor for Houdini's network editor.

When the user drags an asset from our browser and releases it anywhere inside
Houdini's main window, this interceptor catches the Drop event before Houdini's
default handler runs.  This prevents Houdini from creating a raw subnet/file-SOP
from the URI and lets our own loader pipeline handle the asset instead.

Usage
-----
    interceptor = DropInterceptor(parent=self)
    interceptor.asset_dropped.connect(my_handler)

    # Around drag.exec():
    interceptor.begin(entries)   # list[AssetEntry]
    drag.exec(...)
    interceptor.end()

The interceptor is installed as a QApplication-level event filter, so it sees
events delivered to every Qt widget while active.  It only inspects drag events
targeting widgets inside Houdini's main window and only while a drag from our
panel is in flight.  Everything else passes through unmodified.

Entries are stored by reference at drag-start time and emitted directly on drop,
avoiding any JSON round-trip or folder-path lookup that could silently drop items.
"""

try:
    from PySide6.QtWidgets import (
        QApplication, QWidget, QLineEdit, QTextEdit, QAbstractSpinBox, QComboBox,
    )
    from PySide6.QtCore import QObject, QEvent, Signal, QPoint, QRect, Qt, QMimeData, QByteArray
    from PySide6.QtGui import QWindow, QDragEnterEvent, QDragMoveEvent, QDragLeaveEvent, QDropEvent, QCursor
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtWidgets import (
        QApplication, QWidget, QLineEdit, QTextEdit, QAbstractSpinBox, QComboBox,
    )
    from PySide2.QtCore import QObject, QEvent, Signal, QPoint, QRect, Qt, QMimeData, QByteArray
    from PySide2.QtGui import QWindow, QDragEnterEvent, QDragMoveEvent, QDragLeaveEvent, QDropEvent, QCursor
    _PYSIDE6 = False

_INPUT_WIDGETS = (QLineEdit, QTextEdit, QAbstractSpinBox, QComboBox)

from . import debug_log

SOUL_MIME = 'application/x-soul-asset-json'

# native asset-MIME consumers by Qt class (stable H20.5-22) — HOM pane enumeration lies, Material Linker excluded until assettypes 'material' ships; see KNOWN_ISSUES Drag & Drop
_NATIVE_GALLERY_WIDGETS = frozenset(('StageManagerPanel', 'PrototypePanel', 'GalleryView'))
_MATERIAL_LINKER_WIDGET = 'MaterialLinkerWidget'   # materiallinker.mlpanel
_LINKER_SCAN_DEPTH = 12

_EVT_DRAG_ENTER = QEvent.Type.DragEnter if _PYSIDE6 else QEvent.DragEnter
_EVT_DRAG_MOVE  = QEvent.Type.DragMove  if _PYSIDE6 else QEvent.DragMove
_EVT_DROP       = QEvent.Type.Drop      if _PYSIDE6 else QEvent.Drop





class DropInterceptor(QObject):
    """
    Application-level event filter active only while a drag from the Soul Asset
    Browser is in flight.

    Signals
    -------
    asset_dropped(list)
        Emitted when a drop lands on a Houdini widget.
        The list contains the AssetEntry objects that were passed to begin().
    """

    asset_dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = False
        self._entries: list = []
        self._panel_widget = None
        self._internal_drop_targets: list = []
        self._gallery_zones: list = []
        self._gallery_entered = None
        self._gallery_mime = None
        # Global screen position of the most recent drop, captured on the
        # Drop event and read by the panel handler before the signal returns.
        self.last_drop_screen_pos: tuple = None

    # ------------------------------------------------------------------
    # Drag lifecycle — called by _DraggableListWidget around drag.exec()
    # ------------------------------------------------------------------

    def set_panel_widget(self, widget):
        """Top-level panel widget; drops here are cancels (unless over an
        internal drop target)."""
        self._panel_widget = widget

    def set_internal_drop_targets(self, widgets):
        """In-panel widgets that DO accept internal drops (e.g. nav tree).
        Drops over these pass through instead of being cancelled."""
        self._internal_drop_targets = list(widgets) if widgets else []

    def begin(self, entries: list):
        """Activate the interceptor.  *entries* is the list of AssetEntry
        objects being dragged — stored by reference, emitted as-is on drop."""
        self._entries = entries
        self._gallery_zones = self._native_gallery_zones(entries)
        self._active = True
        app = QApplication.instance()
        if app:
            app.removeEventFilter(self)   # prevent double-registration
            app.installEventFilter(self)

    def end(self):
        """Deactivate and uninstall.  Safe to call multiple times."""
        self._active = False
        self._entries = []
        self._gallery_zones = []
        self._gallery_mime = None
        self._send_gallery_leave()
        app = QApplication.instance()
        if app:
            app.removeEventFilter(self)

    # ------------------------------------------------------------------
    # Event filter
    # ------------------------------------------------------------------

    def eventFilter(self, obj, event):
        if not self._active:
            return False

        t = event.type()
        if t not in (_EVT_DRAG_ENTER, _EVT_DRAG_MOVE, _EVT_DROP):
            return False

        # Only intercept drag events that carry our custom MIME sentinel.
        get_mime = getattr(event, 'mimeData', None)
        if get_mime is None or not get_mime().hasFormat(SOUL_MIME):
            return False

        # synthesized delivery: RE_Window's widget targeting never initializes when we consumed its DragEnter elsewhere, so passive pass-through drops die in a null target
        if self._gallery_zones:
            gp = QCursor.pos()
            under = QApplication.widgetAt(gp)
            zone_w, zone_kind = next(
                ((w, k) for rect, w, k in self._gallery_zones if rect.contains(gp)),
                (None, None))
            # ownership check: a pane covering the snapshotted rect must not receive misdelivered gallery events
            if (zone_w is not None and under is not None
                    and (under is zone_w or zone_w.isAncestorOf(under))):
                target = under
                while target is not None and not target.acceptDrops():
                    if target is zone_w:
                        target = None   # nothing inside the zone takes drops here — don't ascend past it
                        break
                    target = target.parentWidget()
                if target is not None:
                    parent = target.parentWidget()
                    # a scroll-area viewport accepts drops but its dropEvent is a no-op — the owning view is the real handler
                    if (parent is not None and hasattr(parent, 'viewport')
                            and parent.viewport() is target):
                        target = parent
                    # asset-format-only mime: consumers prefer uri-list over the asset payload and would reference the raw FBX (huge, unshaded)
                    if self._gallery_mime is None:
                        self._gallery_mime = {}
                    if zone_kind not in self._gallery_mime:
                        try:
                            import hou
                            from .usd_catalog import native_drag_payload
                            # rebuilt per kind: the drag payload may hold the other kind
                            data = native_drag_payload(self._entries, kind=zone_kind)
                            m = QMimeData()
                            m.setData(hou.qt.mimeType.asset, QByteArray(data))
                            self._gallery_mime[zone_kind] = m if data else None
                        except Exception:
                            self._gallery_mime[zone_kind] = None
                    zone_mime = self._gallery_mime.get(zone_kind)
                    if zone_mime is None:
                        self._send_gallery_leave()
                        return False
                    if target is not self._gallery_entered:
                        self._send_gallery_leave()
                        if t != _EVT_DRAG_ENTER:
                            self._deliver_to_target(target, event, gp, _EVT_DRAG_ENTER,
                                                    mime=zone_mime)
                    self._gallery_entered = target
                    self._deliver_to_target(target, event, gp, t, mime=zone_mime)
                    return True
            self._send_gallery_leave()

        # Do not intercept drops on input fields so they can natively receive the text/uri-list path.
        # This preserves the ability to drag an asset into a Houdini parameter field.
        if isinstance(obj, _INPUT_WIDGETS):
            return False

        # A parameter field is drawn in GL inside the network editor, so it is
        # not a widget and never a drop target of its own: delivering to the GL
        # surface hands the drag to the network editor, which builds a node at
        # that canvas position. A field drop therefore stays OURS — the loader
        # reads which node's field it is and swaps that node instead.
        if not isinstance(obj, (QWidget, QWindow)):
            return False

        # Internal drop targets — deliver directly to the target widget and
        # consume the event so other app-level filters never see it.
        # Use QCursor.pos() rather than event-pos extraction; obj may be a
        # Houdini wrapper widget whose coord system isn't the cursor's.
        if self._internal_drop_targets:
            drop_global = QCursor.pos()
            for target in self._internal_drop_targets:
                try:
                    if target is None or not target.isVisible():
                        continue
                    target_rect = QRect(
                        target.mapToGlobal(QPoint(0, 0)),
                        target.size())
                    if not target_rect.contains(drop_global):
                        continue
                    self._deliver_to_target(target, event, drop_global, t)
                    return True
                except Exception:
                    debug_log.exc('drop_deliver', target=type(target).__name__)

        # Ignore drops that land back on our panel (user cancelled the drag).
        # Use geometry hit-test rather than parent-chain walk because Houdini's
        # Python Panel container can insert intermediate wrapper widgets.
        if self._panel_widget is not None and self._panel_widget.isVisible():
            try:
                panel_rect = QRect(
                    self._panel_widget.mapToGlobal(QPoint(0, 0)),
                    self._panel_widget.size())
                drop_global = self._event_global_pos(event, obj)
                if drop_global is not None and panel_rect.contains(drop_global):
                    if t == _EVT_DROP:
                        event.acceptProposedAction()
                        self.end()
                    return True
            except Exception:
                debug_log.exc('drop_panel_hit_test')

        if t in (_EVT_DRAG_ENTER, _EVT_DRAG_MOVE):
            event.acceptProposedAction()
            return True

        if t == _EVT_DROP:
            # event-derived coords can be wrapper-relative (obj is a Houdini wrapper widget) and mis-resolve the pane hit-test
            gp = QCursor.pos()
            self.last_drop_screen_pos = (gp.x(), gp.y())
            self.asset_dropped.emit(self._entries)
            event.acceptProposedAction()
            self.end()
            return True

        return False

    def _send_gallery_leave(self):
        """QDragLeaveEvent to the last synthetically-entered gallery target —
        item views need it to stop autoscroll and clear the drop indicator."""
        target, self._gallery_entered = self._gallery_entered, None
        if target is not None:
            try:
                target.dragLeaveEvent(QDragLeaveEvent())
            except Exception:
                pass

    @staticmethod
    def _inside_material_linker(w) -> bool:
        """Whether *w* sits under a MaterialLinkerWidget. Anchoring on the panel
        class is what keeps linker targets and layout targets apart — they share
        generic view classes, so matching on the view's own name cannot."""
        p, depth = w, 0
        while p is not None and depth < _LINKER_SCAN_DEPTH:
            if type(p).__name__ == _MATERIAL_LINKER_WIDGET:
                return True
            p, depth = p.parentWidget(), depth + 1
        return False

    @classmethod
    def _native_gallery_zones(cls, entries) -> list:
        """(screen rect, zone widget, kind) of visible native consumers, snapshotted
        at drag start — keeps the hot DragMove path scan-free.

        Kind decides which payload each zone receives: layout consumers would
        reference a material's .usd as a component, and Material Linker binds
        assets[0] without checking assettype, so neither may see the other's items.
        """
        try:
            from .usd_catalog import is_gallery_material, is_gallery_model
            want_models = any(is_gallery_model(e) for e in entries)
            want_materials = any(is_gallery_material(e) for e in entries)
            if not (want_models or want_materials):
                return []
            zones = []
            for w in QApplication.allWidgets():
                try:
                    if not w.isVisible():
                        continue
                    is_mat_cand = want_materials and w.acceptDrops()
                    is_mod_cand = want_models and type(w).__name__ in _NATIVE_GALLERY_WIDGETS
                    if not (is_mat_cand or is_mod_cand):
                        continue
                    in_linker = cls._inside_material_linker(w)
                    if is_mat_cand and in_linker:
                        zones.append((QRect(w.mapToGlobal(QPoint(0, 0)), w.size()), w, 'material'))
                    elif is_mod_cand and not in_linker:
                        zones.append((QRect(w.mapToGlobal(QPoint(0, 0)), w.size()), w, 'model'))
                except Exception:
                    pass
            # innermost first: a linker's view sits inside its own panel widget
            zones.sort(key=lambda z: z[0].width() * z[0].height())
            return zones
        except Exception:
            return []

    def _deliver_to_target(self, target, event, drop_global, event_type, mime=None):
        """Synthesize a drag/drop event in target-local coords and invoke the
        target's handler directly. Used to bypass other app-level event
        filters that would otherwise grab the uri-list."""
        # QAbstractItemView.itemAt() expects VIEWPORT coords, not widget
        # coords — using widget coords would offset the highlight by the
        # header height. Map via the viewport when one exists.
        if hasattr(target, 'viewport') and target.viewport() is not None:
            target_pos = target.viewport().mapFromGlobal(drop_global)
        else:
            target_pos = target.mapFromGlobal(drop_global)
        if mime is None:
            mime = event.mimeData()

        try:
            actions = event.possibleActions()
        except AttributeError:
            actions = event.proposedAction() if hasattr(event, 'proposedAction') else Qt.MoveAction
        try:
            buttons = event.mouseButtons()
        except AttributeError:
            buttons = Qt.NoButton
        try:
            modifiers = event.keyboardModifiers()
        except AttributeError:
            modifiers = Qt.NoModifier

        if event_type == _EVT_DRAG_ENTER:
            new_event = QDragEnterEvent(target_pos, actions, mime, buttons, modifiers)
            target.dragEnterEvent(new_event)
        elif event_type == _EVT_DRAG_MOVE:
            new_event = QDragMoveEvent(target_pos, actions, mime, buttons, modifiers)
            target.dragMoveEvent(new_event)
        elif event_type == _EVT_DROP:
            new_event = QDropEvent(target_pos, actions, mime, buttons, modifiers)
            target.dropEvent(new_event)
            self.last_drop_screen_pos = (drop_global.x(), drop_global.y())
            self._gallery_entered = None   # drop consumed — end() must not send a leave after it
            self.end()
        else:
            return

        if new_event.isAccepted():
            event.acceptProposedAction()

    @staticmethod
    def _event_global_pos(event, obj):
        """Extract the global screen position from a drag/drop event."""
        for getter_name in ('globalPosition', 'screenPos', 'globalPos', 'pos'):
            getter = getattr(event, getter_name, None)
            if getter is None:
                continue
            try:
                val = getter()
                if hasattr(val, 'toPoint'):
                    val = val.toPoint()
                if getter_name == 'pos' and isinstance(obj, QWidget):
                    val = obj.mapToGlobal(val)
                return QPoint(int(val.x()), int(val.y()))
            except Exception:
                pass
        return None

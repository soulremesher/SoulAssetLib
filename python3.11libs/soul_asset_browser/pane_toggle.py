"""Smart tab toggle and focus helpers for the SoulAssetLib Python panel."""
from __future__ import annotations

from typing import Optional

_PANEL_INTERFACE_NAME = 'SoulAssetBrowser'

# Remembered previous tab per pane so toggling away from SoulAssetLib returns
# to whichever tab (e.g. Parameter Interface) was open right before.
_PREV_TAB_BY_PANE = {}

# Cached browser tab lookup so repeated Alt+A toggles avoid scanning every
# pane tab in the Houdini desktop on every press.
_CACHED_BROWSER_TAB = None
_CACHED_DESKTOP_KEY = None

_STARTUP_PANEL_RETRIES = 0
_MAX_STARTUP_PANEL_RETRIES = 30
_STARTUP_NO_TAB_CHECKS = 0
_MAX_STARTUP_NO_TAB_CHECKS = 4


def clear_toggle_cache() -> None:
    """Clear cached browser tab and previous-tab history (useful in tests/reloads)."""
    global _CACHED_BROWSER_TAB, _CACHED_DESKTOP_KEY, _STARTUP_PANEL_RETRIES, _STARTUP_NO_TAB_CHECKS
    _CACHED_BROWSER_TAB = None
    _CACHED_DESKTOP_KEY = None
    _STARTUP_PANEL_RETRIES = 0
    _STARTUP_NO_TAB_CHECKS = 0
    _PREV_TAB_BY_PANE.clear()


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


def _safe_tab_name(tab) -> str:
    fn = getattr(tab, 'name', None)
    if callable(fn):
        try:
            val = fn()
            if val:
                return str(val)
        except Exception:
            pass
    return ''


def _safe_same_tab(a, b) -> bool:
    if a is b:
        return True
    if a is None or b is None:
        return False
    try:
        return bool(a == b)
    except Exception:
        return False


def _desktop_key(desktop):
    fn = getattr(desktop, 'name', None)
    if callable(fn):
        try:
            val = fn()
            if val:
                return ('name', str(val))
        except Exception:
            pass
    return None


def _pane_key(pane, fallback_tab=None):
    if pane is not None:
        for attr in ('id', 'name'):
            fn = getattr(pane, attr, None)
            if callable(fn):
                try:
                    val = fn()
                    if val is not None and val != '':
                        return (attr, val)
                except Exception:
                    pass
    tab_name = _safe_tab_name(fallback_tab)
    if tab_name:
        return ('tab', tab_name)
    return ('obj', id(pane))


def _panel_size_for_screen():
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        from PySide2.QtWidgets import QApplication
    screen = QApplication.primaryScreen()
    if screen is None:
        return (1200, 800)
    avail = screen.availableGeometry()
    return (min(int(avail.width() * 0.70), 1800), min(int(avail.height() * 0.72), 1100))


def _is_valid_browser_tab(tab, desktop, hou) -> bool:
    if tab is None:
        return False
    try:
        if tab.type() != hou.paneTabType.PythonPanel:
            return False
        iface = tab.activeInterface()
        if iface is None or iface.name() != _PANEL_INTERFACE_NAME:
            return False
        pane = tab.pane()
        if pane is None:
            return False
        pane_desktop_fn = getattr(pane, 'desktop', None)
        if callable(pane_desktop_fn):
            pane_desktop = pane_desktop_fn()
            if pane_desktop is not None and _desktop_key(pane_desktop) != _desktop_key(desktop):
                return False
        return any(_safe_same_tab(t, tab) for t in pane.tabs())
    except Exception:
        return False


def find_asset_browser_tab(desktop=None):
    """Return the preferred SoulAssetBrowser PythonPanel tab in *desktop*, or None."""
    global _CACHED_BROWSER_TAB, _CACHED_DESKTOP_KEY
    import hou

    if desktop is None:
        desktop = hou.ui.curDesktop()
    if desktop is None:
        return None

    dkey = _desktop_key(desktop)
    if (dkey is not None and dkey == _CACHED_DESKTOP_KEY
            and _is_valid_browser_tab(_CACHED_BROWSER_TAB, desktop, hou)):
        return _CACHED_BROWSER_TAB

    candidates = []
    for tab in desktop.paneTabs():
        try:
            if tab.type() != hou.paneTabType.PythonPanel:
                continue
            iface = tab.activeInterface()
            if iface is not None and iface.name() == _PANEL_INTERFACE_NAME:
                candidates.append(tab)
        except Exception:
            continue

    if not candidates:
        floating_fn = getattr(desktop, 'floatingPanels', None)
        if callable(floating_fn):
            try:
                panels = floating_fn() or ()
            except Exception:
                panels = ()
            for panel in panels:
                try:
                    for tab in panel.paneTabs():
                        if tab.type() != hou.paneTabType.PythonPanel:
                            continue
                        iface = tab.activeInterface()
                        if iface is not None and iface.name() == _PANEL_INTERFACE_NAME:
                            candidates.append(tab)
                except Exception:
                    continue

    if not candidates:
        _CACHED_BROWSER_TAB = None
        _CACHED_DESKTOP_KEY = None
        return None

    if len(candidates) > 1:
        def _rank(tab):
            try:
                pane = tab.pane()
                tabs = list(pane.tabs()) if pane is not None else []
            except Exception:
                tabs = []
            has_parm = False
            for t in tabs:
                if _safe_same_tab(t, tab):
                    continue
                try:
                    if t.type() == hou.paneTabType.Parm:
                        has_parm = True
                        break
                except Exception:
                    continue
            return (1 if len(tabs) > 1 else 0, 1 if has_parm else 0)

        candidates.sort(key=_rank, reverse=True)

    best = candidates[0]
    if dkey is not None:
        _CACHED_BROWSER_TAB = best
        _CACHED_DESKTOP_KEY = dkey
    return best


def _is_browser_currently_visible(tab, pane) -> bool:
    """True only when *tab* is genuinely the active, visible tab in *pane*."""
    try:
        if pane is not None and not _safe_same_tab(pane.currentTab(), tab):
            return False
        if not tab.isCurrentTab():
            return False
    except Exception:
        return False

    try:
        import hou
        shell = getattr(hou.session, 'soul_asset_browser_panel', None)
        if shell is not None and _is_qt_valid(shell) and hasattr(shell, 'isVisible'):
            if not shell.isVisible():
                return False
    except Exception:
        pass
    return True


def _switch_to_browse_subtab(search_text: Optional[str] = None, focus_search: bool = False) -> None:
    try:
        import hou
        shell = getattr(hou.session, 'soul_asset_browser_panel', None)
        if not _is_qt_valid(shell):
            return
        content = getattr(shell, '_content', None)
        if content is None or not _is_qt_valid(content):
            return
        tabs = getattr(content, '_tabs', None)
        if tabs is not None and hasattr(tabs, 'setCurrentIndex'):
            cur_fn = getattr(tabs, 'currentIndex', None)
            if not callable(cur_fn) or cur_fn() != 0:
                tabs.setCurrentIndex(0)
        if not search_text and not focus_search:
            return
        search = getattr(content, '_search', None)
        if search is None:
            return
        if search_text:
            if hasattr(search, 'setPlainText'):
                search.setPlainText(search_text)
            elif hasattr(search, 'setText'):
                search.setText(search_text)
        if focus_search:
            if hasattr(search, 'setFocus'):
                search.setFocus()
            if hasattr(search, 'selectAll'):
                search.selectAll()
    except Exception:
        pass


def _close_quick_search_if_open() -> None:
    try:
        from . import quick_search
        close_fn = getattr(quick_search, 'close_quick_search', None)
        if callable(close_fn):
            close_fn()
    except Exception:
        pass


def open_floating_browser():
    """Raise an existing floating SoulAssetBrowser window or open a new one."""
    global _CACHED_BROWSER_TAB, _CACHED_DESKTOP_KEY
    import hou

    desktop = hou.ui.curDesktop()
    for panel in desktop.floatingPanels():
        try:
            for tab in panel.paneTabs():
                if (tab.type() == hou.paneTabType.PythonPanel
                        and tab.activeInterface() is not None
                        and tab.activeInterface().name() == _PANEL_INTERFACE_NAME):
                    tab.setIsCurrentTab()
                    qt_win = getattr(panel, 'qtWindow', None)
                    if callable(qt_win):
                        w = qt_win()
                        if w is not None and _is_qt_valid(w):
                            w.raise_()
                            w.activateWindow()
                    return tab
        except Exception:
            continue

    iface = hou.pypanel.interfaceByName(_PANEL_INTERFACE_NAME)
    if iface is None:
        hou.ui.displayMessage(
            'SoulAssetBrowser panel not found.\nEnsure the SoulAssetLib package is loaded.',
            severity=hou.severityType.Error,
        )
        return None

    panel = desktop.createFloatingPanel(hou.paneTabType.PythonPanel)
    panel.setSize(_panel_size_for_screen())
    tab = panel.panes()[0].currentTab()
    tab.setActiveInterface(iface)
    dkey = _desktop_key(desktop)
    if dkey is not None:
        _CACHED_BROWSER_TAB = tab
        _CACHED_DESKTOP_KEY = dkey
    return tab


def _resolve_live_prev_tab(prev_entry, tabs_in_pane, browser_tab):
    """Safely resolve a remembered previous tab against *tabs_in_pane*."""
    if prev_entry is None:
        return None
    if isinstance(prev_entry, tuple) and len(prev_entry) == 2:
        prev_tab, prev_name = prev_entry
    else:
        prev_tab, prev_name = prev_entry, _safe_tab_name(prev_entry)

    if prev_tab is not None and not _safe_same_tab(prev_tab, browser_tab):
        for candidate in tabs_in_pane:
            if _safe_same_tab(candidate, prev_tab):
                return candidate

    if prev_name:
        for candidate in tabs_in_pane:
            if not _safe_same_tab(candidate, browser_tab) and _safe_tab_name(candidate) == prev_name:
                return candidate
    return None


def _fallback_tab_in_pane(tabs_in_pane, browser_tab):
    import hou

    for candidate in tabs_in_pane:
        if not _safe_same_tab(candidate, browser_tab):
            try:
                if candidate.type() == hou.paneTabType.Parm:
                    return candidate
            except Exception:
                pass
    for candidate in tabs_in_pane:
        if not _safe_same_tab(candidate, browser_tab):
            return candidate
    return None


def _remember_prev_tab(key, current, browser_tab) -> None:
    if current is not None and not _safe_same_tab(current, browser_tab):
        _PREV_TAB_BY_PANE[key] = (current, _safe_tab_name(current))


def toggle_asset_browser(focus_search: bool = False) -> bool:
    """Toggle between SoulAssetLib and the previously active tab in its pane.

    Returns True when switching TO SoulAssetLib (or opening it floating),
    False when switching back to the previous tab.
    """
    import hou

    _close_quick_search_if_open()

    desktop = hou.ui.curDesktop()
    tab = find_asset_browser_tab(desktop)
    if tab is None:
        open_floating_browser()
        if focus_search:
            _switch_to_browse_subtab(focus_search=True)
        return True

    try:
        pane = tab.pane()
    except Exception:
        pane = None
    if pane is None:
        tab.setIsCurrentTab()
        if focus_search:
            _switch_to_browse_subtab(focus_search=True)
        return True

    key = _pane_key(pane, tab)
    if _is_browser_currently_visible(tab, pane):
        try:
            tabs_in_pane = list(pane.tabs())
        except Exception:
            tabs_in_pane = []
        prev = _resolve_live_prev_tab(_PREV_TAB_BY_PANE.get(key), tabs_in_pane, tab)
        if prev is None:
            prev = _fallback_tab_in_pane(tabs_in_pane, tab)
        if prev is not None and not _safe_same_tab(prev, tab):
            try:
                prev.setIsCurrentTab()
            except Exception:
                pass
        return False

    try:
        current = pane.currentTab()
    except Exception:
        current = None
    _remember_prev_tab(key, current, tab)
    tab.setIsCurrentTab()
    if focus_search:
        _switch_to_browse_subtab(focus_search=True)
    return True


def focus_asset_browser(search_text: Optional[str] = None) -> bool:
    """Activate SoulAssetLib (remembering the previous tab) and open the Browse sub-tab."""
    import hou

    desktop = hou.ui.curDesktop()
    tab = find_asset_browser_tab(desktop)
    if tab is None:
        open_floating_browser()
    else:
        try:
            pane = tab.pane()
        except Exception:
            pane = None
        if pane is not None and not _is_browser_currently_visible(tab, pane):
            try:
                current = pane.currentTab()
            except Exception:
                current = None
            _remember_prev_tab(_pane_key(pane, tab), current, tab)
        tab.setIsCurrentTab()
    _switch_to_browse_subtab(search_text=search_text or None, focus_search=bool(search_text))
    return True


def _restore_tab_now(prev_tab) -> None:
    try:
        prev_tab.setIsCurrentTab()
    except Exception:
        pass


def ensure_docked_panel_started(desktop=None) -> bool:
    """Initialize a docked SoulAssetBrowser panel even when its tab is not in focus.

    Houdini defers calling a Python Panel's onCreateInterface() until the tab
    becomes current for the first time. When docked behind another tab on
    startup, this briefly activates the docked tab (if needed) to construct
    AssetBrowserPanel and start its background library scan, then immediately
    restores the previously active tab without touching _PREV_TAB_BY_PANE.
    Never spawns a floating panel.
    """
    import hou

    if hasattr(hou, 'isUIAvailable') and not hou.isUIAvailable():
        return False

    def _panel_ready() -> bool:
        s = getattr(hou.session, 'soul_asset_browser_panel', None)
        if s is None or not _is_qt_valid(s):
            return False
        content = getattr(s, '_content', None)
        return content is not None and _is_qt_valid(content)

    if _panel_ready():
        return True

    tab = find_asset_browser_tab(desktop)
    if tab is None:
        return False

    root_fn = getattr(tab, 'activeInterfaceRootWidget', None)
    if callable(root_fn):
        try:
            root_fn()
        except Exception:
            pass
        if _panel_ready():
            return True

    try:
        pane = tab.pane()
    except Exception:
        pane = None
    try:
        prev_tab = pane.currentTab() if pane is not None else None
    except Exception:
        prev_tab = None

    try:
        tab.setIsCurrentTab()
    except Exception:
        pass

    if not _panel_ready():
        try:
            import time
            try:
                from PySide6.QtWidgets import QApplication
            except ImportError:
                from PySide2.QtWidgets import QApplication
            app = QApplication.instance()
            if app is not None:
                for _ in range(15):
                    app.processEvents()
                    if _panel_ready():
                        break
                    time.sleep(0.01)
        except Exception:
            pass

    ready = _panel_ready()
    if prev_tab is not None and not _safe_same_tab(prev_tab, tab):
        if ready:
            _restore_tab_now(prev_tab)
        else:
            try:
                try:
                    from PySide6.QtCore import QTimer
                except ImportError:
                    from PySide2.QtCore import QTimer
                QTimer.singleShot(0, lambda t=prev_tab: _restore_tab_now(t))
            except Exception:
                _restore_tab_now(prev_tab)

    return _panel_ready()


def _expand_houdini_path(raw: str, hou) -> str:
    if not raw:
        return ''
    try:
        expanded = hou.text.expandString(raw)
        if expanded:
            return expanded
    except Exception:
        pass
    import os
    return os.path.expandvars(raw)


def _is_hfs_path(path: str, hou) -> bool:
    import os
    if not path:
        return False
    hfs = ''
    try:
        hfs = hou.getenv('HFS') or ''
    except Exception:
        pass
    if not hfs:
        hfs = os.environ.get('HFS', '')
    if not hfs:
        return False
    try:
        norm_p = os.path.normcase(os.path.normpath(path))
        norm_hfs = os.path.normcase(os.path.normpath(hfs)).rstrip('\\/') + os.sep
        return norm_p.startswith(norm_hfs)
    except Exception:
        return False


def _resolve_asset_for_preset_headless(nodes, hou):
    """Resolve (asset_path, capture_nodes) without requiring an open panel."""
    import os

    def _check_userdata(cur):
        try:
            ud = cur.userData('soul_asset_path')
        except Exception:
            ud = None
        if not ud:
            return ''
        exp = _expand_houdini_path(ud, hou)
        if exp and (os.path.exists(exp) or os.path.exists(os.path.dirname(exp))):
            return os.path.normpath(exp)
        return ''

    def _check_hda(cur):
        try:
            defn = cur.type().definition()
            lib_path = defn.libraryFilePath() if defn is not None else ''
        except Exception:
            lib_path = ''
        if not lib_path or lib_path == 'Embedded':
            return ''
        exp = _expand_houdini_path(lib_path, hou)
        if exp and os.path.exists(exp) and not _is_hfs_path(exp, hou):
            return os.path.normpath(exp)
        return ''

    # 1. Selected nodes directly (direct soul_asset_path, then direct HDA)
    for n in nodes:
        p = _check_userdata(n)
        if p:
            return p, nodes
    for n in nodes:
        p = _check_hda(n)
        if p:
            return p, nodes

    # 2. Ancestor containers
    for n in nodes:
        try:
            cur = n.parent()
        except Exception:
            cur = None
        while cur is not None:
            p = _check_userdata(cur) or _check_hda(cur)
            if p:
                return p, [cur]
            try:
                cur = cur.parent()
            except Exception:
                break

    return '', nodes


def save_preset_from_opmenu(node=None) -> bool:
    """Save a preset via OPmenu, warming up a docked panel or running headlessly."""
    import os
    import hou

    panel = getattr(hou.session, 'soul_asset_browser_panel', None)
    if panel is None or not _is_qt_valid(panel):
        try:
            ensure_docked_panel_started()
        except Exception:
            pass
        panel = getattr(hou.session, 'soul_asset_browser_panel', None)

    if panel is not None and _is_qt_valid(panel):
        panel.save_preset(node=node)
        return True

    # Headless fallback when no SoulAssetBrowser panel is open/docked.
    if node is not None:
        if isinstance(node, (list, tuple, set)):
            nodes = [n for n in node if n is not None]
        else:
            nodes = [node]
    else:
        nodes = list(hou.selectedNodes())

    if not nodes:
        hou.ui.displayMessage(
            'Select a node or network first to save a preset.',
            severity=hou.severityType.Warning,
        )
        return False

    asset_path, capture_nodes = _resolve_asset_for_preset_headless(nodes, hou)
    if not asset_path:
        hou.ui.displayMessage(
            'This node/network is not saved in your library yet.\n\n'
            'Open SoulAssetLib to save it to a library first.',
            severity=hou.severityType.Warning,
            title='Save Preset [Soul]',
        )
        return False

    from soul_pipeline import material_presets

    existing_presets = material_presets.list_asset_presets(asset_path)
    default_preset_name = f'Preset {len(existing_presets) + 1}'
    button, name = hou.ui.readInput(
        'Preset version name:',
        buttons=('Save', 'Cancel'),
        title='Save Preset [Soul]',
        initial_contents=default_preset_name,
    )
    if button != 0:
        return False
    name = (name or '').strip()
    if not name or name.lower() == 'default':
        hou.ui.displayMessage(
            "Enter a valid preset name (cannot be empty or 'Default').",
            severity=hou.severityType.Warning,
        )
        return False

    try:
        is_update = any(
            str(p.get('name', '')).strip().lower() == name.lower()
            for p in existing_presets
        )
        preset_data = material_presets.capture_for_asset(capture_nodes, name)
        material_presets.save_asset_preset(asset_path, preset_data)
        base = os.path.basename(asset_path)
        msg = (
            f"Updated preset '{name}' for {base}."
            if is_update
            else f"Saved preset '{name}' for {base}."
        )
        hou.ui.setStatusMessage(msg, severity=hou.severityType.Message)
        return True
    except Exception as exc:
        hou.ui.displayMessage(
            f'Failed to save preset:\n{exc}',
            severity=hou.severityType.Error,
        )
        return False


def schedule_startup_panel_init() -> None:
    """Warm up a docked SoulAssetBrowser tab at startup, retrying until desktop is ready."""
    global _STARTUP_PANEL_RETRIES, _STARTUP_NO_TAB_CHECKS
    try:
        import hou
        if not hou.isUIAvailable():
            return
    except Exception:
        return

    try:
        try:
            from PySide6.QtCore import QTimer
            from PySide6.QtWidgets import QApplication
        except ImportError:
            from PySide2.QtCore import QTimer
            from PySide2.QtWidgets import QApplication
    except Exception:
        return

    app = QApplication.instance()
    desktop = hou.ui.curDesktop() if hasattr(hou, 'ui') and hasattr(hou.ui, 'curDesktop') else None
    ready = False
    win_visible = True
    if app is not None and desktop is not None:
        try:
            desktop.paneTabs()
            ready = True
        except Exception:
            ready = False
        if ready:
            try:
                qt_mod = getattr(hou, 'qt', None)
                main_win_fn = getattr(qt_mod, 'mainWindow', None) if qt_mod is not None else None
                if callable(main_win_fn):
                    main_win = main_win_fn()
                    if main_win is not None and hasattr(main_win, 'isVisible'):
                        win_visible = bool(main_win.isVisible())
            except Exception:
                win_visible = True

    if ready and win_visible:
        if ensure_docked_panel_started(desktop):
            _STARTUP_PANEL_RETRIES = 0
            _STARTUP_NO_TAB_CHECKS = 0
            return
        if find_asset_browser_tab(desktop) is None:
            _STARTUP_NO_TAB_CHECKS += 1
            if _STARTUP_NO_TAB_CHECKS >= _MAX_STARTUP_NO_TAB_CHECKS:
                _STARTUP_PANEL_RETRIES = 0
                return
        else:
            _STARTUP_NO_TAB_CHECKS = 0

    if _STARTUP_PANEL_RETRIES >= _MAX_STARTUP_PANEL_RETRIES:
        return
    _STARTUP_PANEL_RETRIES += 1
    try:
        QTimer.singleShot(500, schedule_startup_panel_init)
    except Exception:
        pass

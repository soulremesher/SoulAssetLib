"""Smart tab toggle and focus helpers for the SoulAssetLib Python panel."""
from __future__ import annotations

from typing import Optional

_PANEL_INTERFACE_NAME = 'SoulAssetBrowser'

# Remembered previous tab per pane so toggling away from SoulAssetLib returns
# to whichever tab (e.g. Parameter Interface) was open right before.
_PREV_TAB_BY_PANE = {}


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
    if fallback_tab is not None:
        fn = getattr(fallback_tab, 'name', None)
        if callable(fn):
            try:
                val = fn()
                if val:
                    return ('tab', val)
            except Exception:
                pass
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


def find_asset_browser_tab(desktop=None):
    """Return the preferred SoulAssetBrowser PythonPanel tab in *desktop*, or None."""
    import hou

    if desktop is None:
        desktop = hou.ui.curDesktop()
    if desktop is None:
        return None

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
        return None

    def _rank(tab):
        pane = tab.pane()
        tabs = list(pane.tabs()) if pane is not None else []
        has_parm = any(
            getattr(t, 'type', lambda: None)() == hou.paneTabType.Parm
            for t in tabs if t != tab
        )
        return (1 if len(tabs) > 1 else 0, 1 if has_parm else 0)

    candidates.sort(key=_rank, reverse=True)
    return candidates[0]


def _is_browser_currently_visible(tab, pane) -> bool:
    """True only when *tab* is genuinely the active, visible tab in *pane*."""
    try:
        if pane is not None and pane.currentTab() != tab:
            return False
        if not tab.isCurrentTab():
            return False
    except Exception:
        return False

    try:
        import hou
        shell = getattr(hou.session, 'soul_asset_browser_panel', None)
        if shell is not None and hasattr(shell, 'isVisible') and not shell.isVisible():
            return False
    except Exception:
        pass
    return True


def _switch_to_browse_subtab(search_text: Optional[str] = None, focus_search: bool = False) -> None:
    try:
        import hou
        shell = getattr(hou.session, 'soul_asset_browser_panel', None)
        content = getattr(shell, '_content', None)
        if content is None:
            return
        tabs = getattr(content, '_tabs', None)
        if tabs is not None and hasattr(tabs, 'setCurrentIndex'):
            tabs.setCurrentIndex(0)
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


def open_floating_browser():
    """Raise an existing floating SoulAssetBrowser window or open a new one."""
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
                        if w is not None:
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
    return tab


def _fallback_tab_in_pane(pane, browser_tab):
    import hou

    tabs = list(pane.tabs())
    for candidate in tabs:
        if candidate != browser_tab:
            try:
                if candidate.type() == hou.paneTabType.Parm:
                    return candidate
            except Exception:
                pass
    for candidate in tabs:
        if candidate != browser_tab:
            return candidate
    return None


def toggle_asset_browser(focus_search: bool = False) -> bool:
    """Toggle between SoulAssetLib and the previously active tab in its pane.

    Returns True when switching TO SoulAssetLib (or opening it floating),
    False when switching back to the previous tab.
    """
    import hou

    desktop = hou.ui.curDesktop()
    tab = find_asset_browser_tab(desktop)
    if tab is None:
        open_floating_browser()
        _switch_to_browse_subtab(focus_search=focus_search)
        return True

    pane = tab.pane()
    if pane is None:
        tab.setIsCurrentTab()
        _switch_to_browse_subtab(focus_search=focus_search)
        return True

    key = _pane_key(pane, tab)
    if _is_browser_currently_visible(tab, pane):
        prev = _PREV_TAB_BY_PANE.get(key)
        tabs_in_pane = list(pane.tabs())
        if prev is None or prev == tab or prev not in tabs_in_pane:
            prev = _fallback_tab_in_pane(pane, tab)
        if prev is not None and prev != tab:
            prev.setIsCurrentTab()
        return False

    current = pane.currentTab()
    if current is not None and current != tab:
        _PREV_TAB_BY_PANE[key] = current
    tab.setIsCurrentTab()
    _switch_to_browse_subtab(focus_search=focus_search)
    return True


def focus_asset_browser(search_text: Optional[str] = None) -> bool:
    """Activate SoulAssetLib (remembering the previous tab) and open the Browse sub-tab."""
    import hou

    desktop = hou.ui.curDesktop()
    tab = find_asset_browser_tab(desktop)
    if tab is None:
        open_floating_browser()
    else:
        pane = tab.pane()
        if pane is not None and not _is_browser_currently_visible(tab, pane):
            current = pane.currentTab()
            if current is not None and current != tab:
                _PREV_TAB_BY_PANE[_pane_key(pane, tab)] = current
        tab.setIsCurrentTab()
    _switch_to_browse_subtab(search_text=search_text or None, focus_search=bool(search_text))
    return True

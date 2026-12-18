"""Drop context — where an external drop is landing, resolved from the screen
position. Hou-optional so the module imports in non-Houdini contexts.
"""


class DropContext:
    """Read-only info about an in-flight external drop. *pane* is the Houdini
    pane under the cursor (or None); consumers decide whether the surface is one
    they support."""
    __slots__ = ('screen_pos', 'paths', 'pane', 'pane_type')

    def __init__(self, screen_pos, paths, pane=None, pane_type=None):
        self.screen_pos = screen_pos
        self.paths = paths
        self.pane = pane
        self.pane_type = pane_type


def network_editor_at_screen(screen_pos):
    """The NetworkEditor pane whose on-screen rect contains *screen_pos*
    ((x, y) global), or None. Mirrors asset_loader._network_editor_at_screen — a
    deterministic hit-test, since the live cursor is unreliable while Qt holds
    the drag grab.
    """
    if screen_pos is None:
        return None
    try:
        import hou
    except Exception:
        return None
    x, y = int(screen_pos[0]), int(screen_pos[1])
    try:
        tabs = list(hou.ui.floatingPaneTabs()) + list(hou.ui.paneTabs())
    except Exception:
        return None
    for pt in tabs:
        try:
            if pt.type() != hou.paneTabType.NetworkEditor:
                continue
            if hasattr(pt, 'isCurrentTab') and not pt.isCurrentTab():
                continue
            if pt.qtScreenGeometry().contains(x, y):
                return pt
        except Exception:
            continue
    return None

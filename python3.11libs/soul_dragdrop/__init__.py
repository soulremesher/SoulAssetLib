"""soul_dragdrop — reusable, dependency-free drag-and-drop service for Soul Houdini tools.

A persistent QApplication-level event filter claims external OS file drops (from the
OS file manager or other apps) over supported Houdini panes and dispatches them to
registered consumers *before* Houdini's own drop handling — which is the only point
that reliably wins against third-party app-level drop handlers (e.g. OD Tools).

Consumers are duck-typed:
    claim(paths, context)  -> bool   # cheap; decides whether to consume the event
    accept(paths, context) -> bool   # do the import; return whether handled

This package never imports a consumer (e.g. soul_asset_browser); consumers import it and
register themselves. Internal in-app drags are NOT handled here — they stay with each
tool's own drag pipeline.
"""
from .service import service
from .context import DropContext

__all__ = ['service', 'DropContext']

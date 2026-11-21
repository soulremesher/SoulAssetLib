"""soul_dragdrop consumer for the asset browser — claims external OS file drops over
the network editor and imports recognized assets through the loader pipeline.

Registered with soul_dragdrop at panel startup, unregistered at teardown. The actual
load runs via the *on_drop* callback the panel supplies (so this stays UI-agnostic).

A single unrecognized file is claimed too (rather than left to vanish — Houdini's
network editor has no native OS-drop handling of its own, see soul_dragdrop's module
docstring) and routes to *on_unrecognized*, which offers the user a manual node-type
choice. Multi-file/folder drops with nothing recognized are left unclaimed: "pick a
node type" doesn't generalize to a batch.
"""
import os

from . import external_drop

# Houdini prompts Open/Merge for these itself — claiming one would replace that
# native prompt with our node-type chooser, which cannot open a scene at all.
_HOUDINI_SCENE_EXTS = {'.hip', '.hipnc', '.hiplc'}


class DropConsumer:

    def __init__(self, on_drop, on_unrecognized=None):
        self._on_drop = on_drop
        self._on_unrecognized = on_unrecognized
        self._claim_cache = (None, False)

    def claim(self, paths, context):
        if context.pane_type != 'NetworkEditor':
            return False
        # claim() fires on every DragMove with the same paths — cache the
        # (possibly disk-touching) recognition so a folder isn't re-scanned per move.
        key = tuple(paths)
        if self._claim_cache[0] == key:
            return self._claim_cache[1]
        result = (external_drop.has_recognized_files(paths)
                  or self._is_fallback_candidate(paths))
        self._claim_cache = (key, result)
        return result

    def _is_fallback_candidate(self, paths):
        return (self._on_unrecognized is not None and len(paths) == 1
                and os.path.isfile(paths[0])
                and os.path.splitext(paths[0])[1].lower() not in _HOUDINI_SCENE_EXTS)

    def accept(self, paths, context):
        # Classification happens in the panel callback so it can honour the
        # browser's prefer-16-bit preference; claim() already confirmed the paths
        # hold recognized (or, absent that, single-file-fallback-eligible) assets.
        if external_drop.has_recognized_files(paths):
            self._on_drop(paths, context.screen_pos)
        elif self._is_fallback_candidate(paths):
            self._on_unrecognized(paths[0], context.screen_pos, context.pane)
        return True

"""Houdini 22+ (Python 3.13) loader shim.

Houdini only scans the pythonX.Ylibs folder matching its own Python, and the
SoulAssetLib code lives once in python3.11libs (pure Python, 3.11+ compatible) — this
startup hook makes it importable instead of duplicating the tree per version.
Houdini execs this file without __file__, so we resolve the package root from
SOULASSETLIB, sys.path (where Houdini already added <package>/python3.13libs),
or hou.findFile().
"""

import os
import sys


def _find_package_root():
    for entry in sys.path:
        if not entry:
            continue
        norm = os.path.normpath(entry)
        if os.path.basename(norm) == 'python3.13libs':
            candidate = os.path.dirname(norm)
            if os.path.isdir(os.path.join(candidate, 'python3.11libs', 'soul_asset_browser')):
                return candidate

    try:
        import hou
        panel = hou.findFile('python_panels/SoulAssetBrowser.pypanel')
        if panel:
            candidate = os.path.dirname(os.path.dirname(os.path.normpath(panel)))
            if os.path.isdir(os.path.join(candidate, 'python3.11libs', 'soul_asset_browser')):
                return candidate
    except Exception:
        pass

    env_root = os.environ.get('SOULASSETLIB', '')
    if env_root and os.path.isdir(os.path.join(env_root, 'python3.11libs', 'soul_asset_browser')):
        return env_root
    return ''


_root = _find_package_root()
if _root:
    os.environ['SOULASSETLIB'] = _root
    _libs = os.path.join(_root, 'python3.11libs')
    if os.path.isdir(_libs):
        if _libs in sys.path:
            sys.path.remove(_libs)
        sys.path.insert(0, _libs)

# Register this machine's asset variables before loading saved node references.
try:
    from soul_asset_browser import machine_config as _soul_machine_config
    _soul_machine_config.apply_env(_soul_machine_config.load())
except Exception:
    pass

try:
    from soul_asset_browser.hda_registry import startup as _soul_register_hdas
    _soul_register_hdas()
except Exception:
    pass

try:
    from soul_asset_browser.shortcuts import install_startup_shortcuts as _soul_install_shortcuts
    _soul_install_shortcuts()
except Exception:
    pass

try:
    from soul_asset_browser.pane_toggle import schedule_startup_panel_init as _soul_init_docked_panel
    _soul_init_docked_panel()
except Exception:
    pass

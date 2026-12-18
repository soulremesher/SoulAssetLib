# Ensure SOULASSETLIB is set on Python 3.11 Houdini startup as well.
import os as _soul_os
import sys as _soul_sys

if not _soul_os.environ.get('SOULASSETLIB'):
    _soul_root = ''
    for _entry in _soul_sys.path:
        if not _entry:
            continue
        _norm = _soul_os.path.normpath(_entry)
        if _soul_os.path.basename(_norm) == 'python3.11libs':
            _cand = _soul_os.path.dirname(_norm)
            if _soul_os.path.isdir(_soul_os.path.join(_cand, 'python3.11libs', 'soul_asset_browser')):
                _soul_root = _cand
                break
    if not _soul_root:
        try:
            import hou as _soul_hou
            _panel = _soul_hou.findFile('python_panels/SoulAssetBrowser.pypanel')
            if _panel:
                _cand = _soul_os.path.dirname(_soul_os.path.dirname(_soul_os.path.normpath(_panel)))
                if _soul_os.path.isdir(_soul_os.path.join(_cand, 'python3.11libs', 'soul_asset_browser')):
                    _soul_root = _cand
        except Exception:
            pass
    if _soul_root:
        _soul_os.environ['SOULASSETLIB'] = _soul_root

# Library variables and known HDA definitions are ready before scene loading.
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

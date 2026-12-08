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

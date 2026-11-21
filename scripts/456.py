"""SoulAssetLib scene load hook.

Automatically initializes persistent project variables ($JOB, $ASSETS, etc.)
whenever a .hip scene is loaded.
"""
try:
    from soul_tools.project_vars import apply_saved_project_variables
    apply_saved_project_variables()
except Exception:
    pass

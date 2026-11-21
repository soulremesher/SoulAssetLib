"""SoulAssetLib tools have no commercial edition restrictions."""

def require_license(tool_label: str) -> bool:
    """Compatibility with existing tool entry points; all bundled tools run."""
    return True

# Auto-apply saved project variables on scene load/clear
try:
    import hou
    from .project_vars import apply_saved_project_variables

    def _on_hip_event(event_type):
        if event_type in (hou.hipFileEventType.AfterLoad, hou.hipFileEventType.AfterClear):
            apply_saved_project_variables()

    hou.hipFile.addEventCallback(_on_hip_event)
except Exception:
    pass

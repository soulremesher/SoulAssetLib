"""Explicit loading of digital asset and Houdini recipe library files."""

def load(path, parent, position=None):
    from .fs_utils import is_backup_path
    if is_backup_path(path):
        raise ValueError('Cannot load backup asset file: {}'.format(path))
    import hou
    definitions = hou.hda.definitionsInFile(path)
    if not definitions:
        raise ValueError('This file contains no digital asset definitions.')
    hou.hda.installFile(path, change_oplibraries_file=False)
    # Data definitions are native recipes: installation makes them available in
    # Houdini's existing recipe menus, which apply their original data verbatim.
    category = parent.childTypeCategory() if parent is not None else None
    matches = [d for d in definitions if d.nodeTypeCategory() == category]
    if not matches:
        if all(d.nodeTypeCategory().name() == 'Data' for d in definitions):
            if hou.isUIAvailable():
                hou.ui.setStatusMessage('Recipe library installed. Apply it from Houdini Recipes.')
            return None
        target_name = parent.path() if parent is not None else 'root'
        cat_name = category.name() if category is not None else 'unknown'
        req_cats = ', '.join(sorted({d.nodeTypeCategory().name() for d in definitions}))
        msg = f"Digital asset installed, but cannot be placed in '{target_name}' ({cat_name} context).\n\nCompatible context: {req_cats}"
        if hou.isUIAvailable():
            hou.ui.displayMessage(msg, severity=hou.severityType.Warning, title="Context Mismatch")
            return None
        raise ValueError(msg)
    # Explicitly loading this card must use this file's definition, even if a
    # same-named type from another library is currently preferred.
    matches[0].setIsPreferred(True)
    node = parent.createNode(matches[0].nodeTypeName())
    try:
        node.setUserData('soul_asset_path', str(path))
    except Exception:
        pass
    if position is not None:
        node.setPosition(position)
    return node

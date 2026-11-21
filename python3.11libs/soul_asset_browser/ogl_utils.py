# OpenGL texture parameter utilities
import contextlib

import hou


def _find_ogl_folder_index(ptg):
    """
    Find the index of the existing OpenGL folder in a parm template group
    by looking for a folder that contains parms with 'ogl_' prefix.
    Returns the index or None if not found.
    """
    for i, entry in enumerate(ptg.entries()):
        if not isinstance(entry, hou.FolderParmTemplate):
            continue
        names = [p.name() for p in entry.parmTemplates()]
        if any(n.startswith('ogl_') for n in names):
            return i
    return None


def add_or_update_OGLTextures(node, diffuse_filepath, opacity_filepath=None):
    """
    Add OGL texture parameters to a material node for viewport display.
    The OGLTextures folder is inserted directly after the existing OpenGL
    folder if one is found, otherwise appended at the end.
    """
    ptg = node.parmTemplateGroup()
    rebuilt = False

    if ptg.find('ogl_tex1'):
        # Re-adding a name the container already ships makes Houdini reject the
        # whole group — Octane's subnet builder ships these, defaulting tex off.
        node.parm('ogl_tex1').set(diffuse_filepath)
        if ptg.find('ogl_use_tex1'):
            node.parm('ogl_use_tex1').set(1)
    else:
        rebuilt = True
        folder = hou.FolderParmTemplate(
            'ogl_textures', 'OGLTextures', folder_type=hou.folderType.Tabs)
        folder.addParmTemplate(
            hou.ToggleParmTemplate('ogl_use_tex1', 'Use Texture for OGL', default_value=True))
        folder.addParmTemplate(
            hou.StringParmTemplate('ogl_tex1', 'OpenGL Texture File', 1,
                default_value=[diffuse_filepath],
                string_type=hou.stringParmType.Regular))

        existing_ogl_idx = _find_ogl_folder_index(ptg)
        if existing_ogl_idx is not None:
            ptg.insertAfter(ptg.entries()[existing_ogl_idx], folder)
        elif ptg.entries():
            ptg.insertBefore(ptg.entries()[0], folder)
        else:
            ptg.append(folder)

    if opacity_filepath:
        if ptg.find('ogl_opacitymap'):
            node.parm('ogl_opacitymap').set(opacity_filepath)
            if ptg.find('ogl_use_opacitymap'):
                node.parm('ogl_use_opacitymap').set(1)
        else:
            templates = (
                hou.ToggleParmTemplate('ogl_use_opacitymap', 'Use Opacity Map',
                                       default_value=True),
                hou.StringParmTemplate('ogl_opacitymap', 'OGL Opacity Map', 1,
                    default_value=[opacity_filepath],
                    string_type=hou.stringParmType.Regular))
            for tmpl in templates:
                # Re-resolved per append: the group holds copies, so a handle
                # taken before an append no longer matches afterwards.
                try:
                    ptg.appendToFolder(ptg.containingFolder('ogl_tex1'), tmpl)
                except Exception:
                    ptg.append(tmpl)   # ogl_tex1 sits at the top level
                rebuilt = True

    if rebuilt:
        node.setParmTemplateGroup(ptg)

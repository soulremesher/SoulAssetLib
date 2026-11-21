"""Executed only by background Blender, never inside Houdini."""
import json
from pathlib import Path
import sys


def main():
    import bpy
    args = json.loads(Path(sys.argv[sys.argv.index('--') + 1]).read_text())
    source, output = Path(args['source']), Path(args['output'])
    bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    # Asset-browser .blend files may store collections without linking to a scene.
    if not any(o.type == 'MESH' for o in scene.objects):
        collections = [c for c in bpy.data.collections if c.asset_data]
        for collection in collections:
            if collection.name not in scene.collection.children:
                scene.collection.children.link(collection)
        for obj in bpy.data.objects:
            if obj.asset_data and obj.name not in scene.objects:
                scene.collection.objects.link(obj)
    meshes = [o for o in scene.objects if o.type == 'MESH']
    if not meshes:
        raise ValueError('No mesh objects found in the scene or asset collections.')
    dependencies = {str(source.resolve())}
    missing = []
    for library in bpy.data.libraries:
        path = Path(bpy.path.abspath(library.filepath)).resolve()
        if not path.is_file():
            missing.append(str(path))
        else:
            dependencies.add(str(path))
    for image in bpy.data.images:
        if image.source in ('FILE', 'TILED') and image.filepath and not image.packed_file:
            raw = bpy.path.abspath(image.filepath, library=image.library)
            paths = [raw.replace('<UDIM>', str(tile.number)) for tile in image.tiles] if image.source == 'TILED' else [raw]
            for value in paths:
                path = Path(value).resolve()
                if path.is_file():
                    dependencies.add(str(path))
                elif image.users:
                    missing.append(str(path))
    if missing:
        raise ValueError('Missing source dependencies: ' + '; '.join(missing[:10]))
    stamps = [[p, Path(p).stat().st_size, Path(p).stat().st_mtime_ns] for p in sorted(dependencies)]
    properties = bpy.ops.export_scene.fbx.get_rna_type().properties.keys()
    options = dict(
        filepath=str(output),
        check_existing=False,
        use_selection=False,
        use_visible=False,
        bake_anim=False,
        object_types={'MESH'},
        use_mesh_modifiers=True,
        mesh_smooth_type='FACE',
        path_mode='COPY',
        embed_textures=True,
        axis_up='Y',
        axis_forward='-Z',
    )
    result = bpy.ops.export_scene.fbx(**{k: v for k, v in options.items() if k in properties})
    if 'FINISHED' not in result:
        raise RuntimeError('FBX exporter did not finish.')
    for path, size, mtime in stamps:
        stat = Path(path).stat()
        if (stat.st_size, stat.st_mtime_ns) != (size, mtime):
            raise RuntimeError('A dependency changed during export: ' + path)
    (output.parent / 'conversion.json').write_text(json.dumps({
        'source': str(source), 'blender_version': bpy.app.version_string,
        'mesh_count': len(meshes), 'dependencies': stamps,
        'materials': 'Self-contained FBX with embedded textures; arbitrary procedural shaders are not baked.'}, indent=2))


if __name__ == '__main__':
    main()

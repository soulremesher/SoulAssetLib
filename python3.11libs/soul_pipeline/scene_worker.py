"""Run with hython in a separate process; never modifies the interactive scene."""
import json
from pathlib import Path
import sys


def main():
    import hou
    source, destination = sys.argv[1:3]
    destination = Path(destination)
    manifest = json.loads((destination / 'manifest.json').read_text(encoding='utf-8'))
    copied = {item['source']: destination / item['relative'] for item in manifest['files']}
    hda_libraries = []
    import os
    for row in manifest['references']:
        if row.get('kind') == 'hda':
            for original in row['files']:
                local = str(copied[os.path.normcase(os.path.abspath(original))])
                hou.hda.installFile(local, change_oplibraries_file=False)
                hda_libraries.append((original, local))
    hou.hipFile.load(source, suppress_save_prompt=True, ignore_load_warnings=False)
    embedded_types = set()
    for original, local in hda_libraries:
        for definition in hou.hda.definitionsInFile(local):
            definition.copyToHDAFile('Embedded')
            embedded_types.add((definition.nodeTypeCategory().name(), definition.nodeTypeName()))
    for definition in hou.hda.definitionsInFile('Embedded'):
        if (definition.nodeTypeCategory().name(), definition.nodeTypeName()) in embedded_types:
            definition.setIsPreferred(True)
    # Only changes this isolated process's installed definitions, not library files.
    for original, local in hda_libraries:
        for path in (original, local):
            if path in hou.hda.loadedFiles():
                hou.hda.uninstallFile(path, change_oplibraries_file=False)
    for row in manifest['remaps']:
        parm = hou.parm(row['parm'])
        if parm is None or parm.keyframes() or parm.unexpandedString() != row['old']:
            raise ValueError('Saved scene differs from scanned scene: ' + row['parm'])
        parm.set(row['new'])
    # Redirect known output parameters to avoid carrying the original output location.
    for row in manifest['references']:
        if row['status'] == 'output' and row.get('parm'):
            parm = hou.parm(row['parm'])
            if parm is not None:
                parm.set('$HIP/render/' + parm.node().name() + '/' + Path(row['raw']).name)
    target = destination / Path(source).name
    if target.exists():
        raise ValueError('Scene target already exists.')
    hou.hipFile.save(str(target), save_to_recent_files=False)
    manifest.update(status='scene_collected', scene=target.name)
    (destination / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print('SOUL_COLLECTION_COMPLETE')


if __name__ == '__main__':
    main()

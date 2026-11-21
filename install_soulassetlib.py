"""Run using Houdini's Python Shell. Registers this folder; does not copy assets."""
import json
import os
from pathlib import Path


def install(root=None, preference_dir=None):
    root = Path(root or Path(__file__).resolve().parent)
    if preference_dir is None:
        import hou
        preference_dir = hou.homeHoudiniDirectory()
    if not (root / 'python_panels/SoulAssetBrowser.pypanel').is_file():
        raise ValueError('Not a SoulAssetLib installation folder: ' + str(root))
    directory = Path(preference_dir) / 'packages'
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / 'SoulAssetLib.json'
    config = {'path': root.as_posix(), 'load_package_once': True}
    if target.exists():
        target.with_suffix('.json.bak').write_bytes(target.read_bytes())
    temporary = target.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(config, indent=2), encoding='utf-8')
    os.replace(temporary, target)
    print('Registered SoulAssetLib. Restart Houdini, then open SoulAssetLib > Asset Browser.')
    return target


if __name__ == '__main__':
    install()

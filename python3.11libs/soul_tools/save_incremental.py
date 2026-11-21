import os
import re


def next_version_path(path):
    folder, filename = os.path.split(os.path.abspath(path))
    stem, extension = os.path.splitext(filename)
    if extension.lower() == '.gz':
        stem, hip_extension = os.path.splitext(stem)
        extension = hip_extension + extension
    match = re.fullmatch(r'(.*?)([0-9]+)', stem)
    prefix = match[1] if match else stem
    number = int(match[2]) if match else 0
    padding = len(match[2]) if match else 1
    pattern = re.compile(re.escape(os.path.normcase(prefix)) + r'([0-9]+)' + re.escape(os.path.normcase(extension)))
    with os.scandir(folder) as entries:
        for entry in entries:
            sibling = pattern.fullmatch(os.path.normcase(entry.name))
            if sibling:
                number = max(number, int(sibling[1]))
    return os.path.join(folder, '{}{:0{}d}{}'.format(prefix, number + 1, padding, extension))


def save_incremental():
    import hou
    original_name = hou.hipFile.name()
    original_path = hou.hipFile.path()
    os.makedirs(os.path.dirname(original_path), exist_ok=True)
    while True:
        target = next_version_path(original_path)
        try:
            descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
        except FileExistsError:
            continue
        reserved = os.fstat(descriptor)
        os.close(descriptor)
        break
    try:
        hou.hipFile.save(target.replace(os.sep, '/'))
    except Exception:
        hou.hipFile.setName(original_name)
        try:
            current = os.stat(target, follow_symlinks=False)
            if current.st_ino == reserved.st_ino and current.st_dev == reserved.st_dev and current.st_size == 0:
                os.unlink(target)
        except OSError:
            pass
        raise
    return target

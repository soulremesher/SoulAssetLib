"""Blender conversion jobs, versioned cache and Poly Haven classification."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import uuid

VERSION = 3


def is_model(path):
    """Poly Haven HDRI/material .blend wrappers must not become model cards."""
    info = Path(path).parent / 'info.json'
    if info.is_file():
        try:
            from soul_asset_browser.scan_session import read_json
            data = read_json(info)
            if data.get('type') in (0, 1, 2):
                return data['type'] == 2
        except (ValueError, OSError):
            pass
    return True


def discover(root):
    return sorted(p for p in Path(root).rglob('*.blend') if is_model(p))


def default_cache():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'SoulAssetLib' / 'blend-cache'


def sibling_cache(source):
    source = Path(source).resolve()
    return source.parent / '.soulassetlib' / source.stem


def published_source(path):
    path = Path(path)
    for stem in (path.stem, path.stem.removesuffix('_soul')):
        source = path.with_name(stem + '.blend')
        record = sibling_cache(source) / 'published.json'
        try:
            if source.is_file() and json.loads(record.read_text())['name'] == path.name:
                return str(source)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return None


def publish(source, folder):
    """Publish a self-contained sibling FBX next to the source .blend file."""
    source, folder = Path(source).resolve(), Path(folder).resolve()
    root = sibling_cache(source)
    root.mkdir(parents=True, exist_ok=True)
    ownership = root / 'published.json'
    lock = root / 'publish.lock'
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        try:
            age = time.time() - lock.stat().st_mtime
        except OSError:
            age = 0.0
        if age > 300.0:
            try:
                lock.unlink(missing_ok=True)
                descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except OSError:
                raise RuntimeError(f'Another Blender publish is already running for {source.name} (lock: {lock})') from exc
        else:
            raise RuntimeError(f'Another Blender publish is already running for {source.name} (lock: {lock})') from exc
    try:
        previous = json.loads(ownership.read_text()) if ownership.exists() else {}
        target = source.with_suffix('.fbx')
        if previous:
            target = source.parent / previous['name']
            if target.parent != source.parent:
                raise ValueError('Invalid sibling FBX publication path.')
            if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != previous['sha256']:
                raise ValueError('The converted FBX was edited externally; move it aside before rebuilding: ' + str(target))
        elif target.exists():
            target = source.with_name(source.stem + '_soul.fbx')
            if target.exists():
                raise ValueError('FBX files already exist; no unrelated files were overwritten: ' + str(target))
        staged_fbx = folder / 'model.fbx'
        if not staged_fbx.is_file():
            raise ValueError('Converted FBX not found: ' + str(staged_fbx))
        temporary = root / (uuid.uuid4().hex + '.fbx.tmp')
        shutil.copy2(staged_fbx, temporary)
        os.replace(temporary, target)
        temporary = root / (uuid.uuid4().hex + '.json.tmp')
        temporary.write_text(json.dumps({'name': target.name, 'sha256': hashlib.sha256(target.read_bytes()).hexdigest()}))
        os.replace(temporary, ownership)
        return str(target)
    finally:
        os.close(descriptor)
        lock.unlink()


def detect_blender():
    candidates = [os.environ.get('SOUL_BLENDER_EXE', ''), shutil.which('blender') or '']
    base = Path(os.environ.get('PROGRAMFILES', 'C:/Program Files')) / 'Blender Foundation'
    candidates.extend(str(p) for p in sorted(base.glob('Blender*/blender.exe'), reverse=True))
    return next((p for p in candidates if p and Path(p).is_file()), '')


def stamp(path):
    path = Path(path).resolve()
    stat = path.stat()
    return [str(path), stat.st_size, stat.st_mtime_ns]


def key(source, executable):
    worker_hash = hashlib.sha256(Path(__file__).with_name('blend_worker.py').read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps([VERSION, worker_hash, stamp(source), stamp(executable)]).encode()).hexdigest()[:24]


def convert(source, executable, cache=None, force=False, cancel=lambda: False, progress=None):
    source, executable = Path(source).resolve(), Path(executable).resolve()
    if source.suffix.lower() != '.blend' or not source.is_file():
        raise ValueError('Choose an existing .blend file.')
    if not executable.is_file():
        raise ValueError('Choose the Blender executable in Blender Conversion settings.')
    # Keep the public FBX and all of its dependencies beside the original asset unless caller supplied a cache.
    cache = Path(cache).resolve() if cache is not None else sibling_cache(source)
    try:
        cache.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PermissionError('Cannot save FBX beside this Blender file. Use a writable library folder: ' + str(source.parent)) from exc
    if not force:
        hit = cached(source, executable, cache)
        if hit:
            return hit
    base_key = key(source, executable)
    folder = cache / (base_key + '-' + uuid.uuid4().hex[:8])
    folder.mkdir()
    marker = folder / 'INCOMPLETE.txt'
    marker.write_text('Conversion incomplete. See blender.log.\n')
    request = folder / 'request.json'
    request.write_text(json.dumps({'source': str(source), 'output': str(folder / 'model.fbx')}))
    before = stamp(source)
    command = [str(executable), '--background', '--factory-startup', '--disable-autoexec',
               '--python-exit-code', '1', '--python', str(Path(__file__).with_name('blend_worker.py')),
               '--', str(request)]
    with (folder / 'blender.log').open('w', encoding='utf-8') as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            started = time.monotonic()
            while process.poll() is None:
                if cancel():
                    raise RuntimeError('Conversion cancelled. Completed assets remain usable.')
                if time.monotonic() - started > 1800:
                    raise RuntimeError('Blender conversion exceeded 30 minutes. See ' + str(folder / 'blender.log'))
                time.sleep(.1)
            if process.returncode:
                reason = 'Windows denied Blender startup. ' if process.returncode & 0xffffffff == 0xc0000022 else ''
                raise RuntimeError('{}Blender failed (exit {}). Log: {}'.format(reason, process.returncode, folder / 'blender.log'))
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    record_path = folder / 'conversion.json'
    record = json.loads(record_path.read_text(encoding='utf-8'))
    if not (folder / 'model.fbx').is_file() or not record.get('mesh_count'):
        raise ValueError('Blender produced no geometry. See ' + str(folder / 'blender.log'))
    if before != stamp(source):
        raise ValueError('Source changed during conversion. Please retry.')
    record['exports'] = [stamp(p) for p in folder.rglob('*') if p.is_file()
                         and p.name not in ('conversion.json', 'blender.log', 'request.json', 'INCOMPLETE.txt')]
    record_path.write_text(json.dumps(record, indent=2), encoding='utf-8')
    public = publish(source, folder)
    record['public_fbx'] = public
    record['public_stamp'] = stamp(public)
    record_path.write_text(json.dumps(record, indent=2), encoding='utf-8')
    marker.unlink()
    # A small atomic pointer indexes immutable generations without overwriting them.
    pointer = cache / (base_key + '.json')
    temp = cache / (base_key + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(json.dumps({'folder': str(folder)}), encoding='utf-8')
    os.replace(temp, pointer)
    return public


def cached(source, executable, cache):
    try:
        root = Path(cache).resolve() if cache is not None else sibling_cache(source)
        pointer = root / (key(source, executable) + '.json')
        folder = Path(json.loads(pointer.read_text())['folder']).resolve()
        if folder.parent != root or (folder / 'INCOMPLETE.txt').exists():
            return None
        record = json.loads((folder / 'conversion.json').read_text())
        if not (folder / 'model.fbx').is_file():
            return None
        if any(stamp(d[0]) != d for d in record['dependencies']):
            return None
        if any(stamp(d[0]) != d for d in record.get('exports', [])):
            return None
        if stamp(record['public_fbx']) != record['public_stamp']:
            return None
        return record['public_fbx']
    except (OSError, ValueError, KeyError, TypeError):
        return None

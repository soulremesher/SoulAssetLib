"""Build identity for the About menu entry (and the future auto-updater)."""
import functools
import os

from ._version import __version__


def _soulassetlib_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _read(path):
    with open(path, encoding='utf-8') as fh:
        return fh.read().strip()


def _git_describe(root):
    """Branch + short sha from direct .git file reads — spawning git.exe from
    inside Houdini reliably hit its 1.5s timeout, so About stalled ~3s and then
    dropped the branch/sha anyway."""
    git_dir = os.path.join(root, '.git')
    if not os.path.exists(git_dir):
        return None
    try:
        if os.path.isfile(git_dir):   # agent worktree: '.git' is a gitdir pointer
            pointer = _read(git_dir)
            if not pointer.startswith('gitdir: '):
                return '', ''
            git_dir = os.path.normpath(os.path.join(root, pointer[len('gitdir: '):]))
        head = _read(os.path.join(git_dir, 'HEAD'))
        if not head.startswith('ref: '):
            return '', head[:7]   # detached HEAD is the raw sha
        ref = head[len('ref: '):]
        branch = ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref
        search_dirs = [git_dir]
        commondir = os.path.join(git_dir, 'commondir')   # worktree gitdirs point refs at the main .git
        if os.path.isfile(commondir):
            search_dirs.append(os.path.normpath(os.path.join(git_dir, _read(commondir))))
        for d in search_dirs:
            ref_path = os.path.join(d, *ref.split('/'))
            if os.path.isfile(ref_path):
                return branch, _read(ref_path)[:7]
        for d in search_dirs:
            packed = os.path.join(d, 'packed-refs')
            if os.path.isfile(packed):
                with open(packed, encoding='utf-8') as fh:
                    for line in fh:
                        parts = line.split()
                        if len(parts) == 2 and parts[1] == ref:
                            return branch, parts[0][:7]
        return branch, ''
    except Exception:
        return '', ''


@functools.cache
def build_string():
    """A released build (no .git) shows the bare version; a dev checkout adds a
    -dev marker with branch @ short-sha so we can tell exactly what's running."""
    base = __version__[:-4] if __version__.endswith('-dev') else __version__   # _version.py may already carry -dev; append the marker once
    git = _git_describe(_soulassetlib_root())
    if git is None:
        return base
    branch, sha = git
    if branch and sha:
        return '{}-dev · {} @ {}'.format(base, branch, sha)
    if branch or sha:
        return '{}-dev · {}'.format(base, branch or sha)
    return '{}-dev'.format(base)


def edition_string():
    return 'SoulAssetLib - Unrestricted'


def upgrade_url():
    return None

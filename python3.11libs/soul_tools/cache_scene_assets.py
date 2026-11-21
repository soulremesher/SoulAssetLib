import json
import os
import shutil
import hou


def _atomic_copy(remote, local):
    """Copy remote->local atomically (temp + os.replace) so an interrupted copy
    never leaves a truncated file that later reads as 'cached'."""
    dest_dir = os.path.dirname(local)
    tmp = ''
    try:
        os.makedirs(dest_dir, exist_ok=True)
        tmp = os.path.join(dest_dir, f".{os.path.basename(local)}.soulassetlibtmp")
        shutil.copy2(remote, tmp)
        os.replace(tmp, local)
        return True
    except Exception as e:
        print(f"SoulAssetLib copy error for {remote}: {e}")
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
        return False


def run_cache():
    from soul_asset_browser.libraries.base import _ondemand_cache_allowed
    if not _ondemand_cache_allowed():
        hou.ui.displayMessage(
            "On-demand caching is disabled on this machine.\n"
            "Set SOULASSETLIB_ONDEMAND_CACHE = 1 in your SoulAssetLib package json to enable it.",
            severity=hou.severityType.Message, title="Download Missing Assets")
        return

    tools_dir = os.path.dirname(os.path.abspath(__file__))
    package_root = os.path.dirname(os.path.dirname(tools_dir))
    user_libs_file = os.path.join(package_root, 'user_libraries.json')

    if not os.path.isfile(user_libs_file):
        hou.ui.displayMessage("No user libraries configuration found.", severity=hou.severityType.Warning)
        return

    try:
        with open(user_libs_file, 'r') as f:
            data = json.load(f)
    except Exception as e:
        hou.ui.displayMessage(f"Failed to load user libraries: {e}", severity=hou.severityType.Error)
        return

    libs = data.get('libraries', [])
    active_libs = []
    for lib in libs:
        # User libraries with On-Demand Caching enabled only — never touch managed GSG/Quixel/Fab trees.
        if lib.get('type', 'user').lower() != 'user' or not lib.get('synced_cache_mode', False):
            continue
        path = lib.get('path', '')
        if path:
            from soul_asset_browser.libraries.base import effective_remote_root, cache_roots_conflict

            def _expand(p):
                try:
                    return hou.text.expandString(p)
                except Exception:
                    return os.path.expandvars(p)
            local_exp = _expand(path)
            remote_exp = _expand(effective_remote_root(local_exp, lib.get('remote_root', ''), _expand))
            if local_exp and remote_exp and not cache_roots_conflict(local_exp, remote_exp):
                active_libs.append({
                    'name': lib.get('name', ''),
                    'local_raw': path,
                    'local_exp': os.path.normpath(local_exp),
                    'remote_exp': os.path.normpath(remote_exp)
                })

    if not active_libs:
        hou.ui.displayMessage("No libraries configured with On-Demand Caching (Remote Source Root).", severity=hou.severityType.Message)
        return

    btn = hou.ui.displayMessage(
        "Scan active scene for missing library assets to download and cache locally?",
        buttons=("Scan", "Cancel"),
        default_choice=0,
        close_choice=1,
        title="Download Missing Assets"
    )
    if btn != 0:
        return

    missing_jobs = []
    with hou.InterruptableOperation("Scanning scene parameters...", open_interrupt_dialog=True) as op:
        nodes = hou.node('/').allSubChildren()
        num_nodes = len(nodes)

        for idx, node in enumerate(nodes):
            op.updateProgress(float(idx) / num_nodes)
            try:
                parms = node.parms()
            except Exception:
                continue

            for parm in parms:
                if parm.parmTemplate().dataType() == hou.parmDataType.String:
                    val = parm.eval()
                    if not val or not isinstance(val, str):
                        continue

                    try:
                        expanded = hou.text.expandString(val)
                    except Exception:
                        expanded = os.path.expandvars(val)

                    expanded_norm = os.path.normpath(expanded)
                    if os.path.exists(expanded_norm):
                        continue

                    for lib in active_libs:
                        try:
                            rel = os.path.relpath(expanded_norm, lib['local_exp'])
                            if not rel.startswith('..') and not os.path.isabs(rel):
                                remote_path = os.path.join(lib['remote_exp'], rel).replace(os.path.sep, '/')
                                missing_jobs.append((remote_path, expanded_norm, parm.path()))
                                break
                        except ValueError:
                            continue

    if not missing_jobs:
        hou.ui.displayMessage("No missing cached library assets found in this scene.", severity=hou.severityType.Message)
        return

    if not any(os.path.isdir(lib['remote_exp']) for lib in active_libs):
        hou.ui.displayMessage(
            "Can't reach the remote source. Check your network connection.",
            severity=hou.severityType.Warning, title="Download Missing Assets")
        return

    num_files = len(missing_jobs)
    unique_missing = list({(remote, local) for remote, local, _ in missing_jobs})
    num_unique = len(unique_missing)

    btn = hou.ui.displayMessage(
        f"Found {num_files} missing file references in scene nodes ({num_unique} unique assets).\n"
        "Would you like to download them now from the NAS?",
        buttons=("Download", "Cancel"),
        default_choice=0,
        close_choice=1,
        title="Download Missing Assets"
    )
    if btn != 0:
        return

    downloaded_count = 0
    with hou.InterruptableOperation(
            "Downloading missing assets...",
            open_interrupt_dialog=True) as operation:

        for i, (remote, local) in enumerate(unique_missing):
            if not os.path.exists(remote):
                continue

            operation.updateProgress(float(i) / num_unique)

            if _atomic_copy(remote, local):
                downloaded_count += 1

    hou.ui.displayMessage(
        f"Cached {downloaded_count} of {num_unique} files locally.\n"
        "Reload the affected nodes/textures if they don't refresh automatically.",
        severity=hou.severityType.Message
    )

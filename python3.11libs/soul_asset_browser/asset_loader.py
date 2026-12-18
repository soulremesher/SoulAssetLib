import contextlib
import fnmatch
import json
import math
import os
import posixpath
import re
import sys
from pathlib import Path

import hou

from typing import Any, Dict, List, Optional, Tuple
from .libraries.base import AssetEntry
from .instance_methods import DEFAULT as DEFAULT_INSTANCE_METHOD
from .instance_methods import POINT_INSTANCER
from .instance_methods import SCATTER_INSTANCES
from .instance_methods import VALUES as INSTANCE_METHOD_VALUES
from .sop_modes import DEFAULT as DEFAULT_SOP_MODE
from .sop_modes import EXTERNAL, INTERNAL
from .sop_modes import VALUES as SOP_MODE_VALUES
from . import palette_interp
from .libraries.user import is_vdb, pick_resolution, geo_ext_split
from .renderers.base import (
    MaterialBuilder, RendererUnavailableError, _set_parm,
    detect_channel_from_path, is_mono_channel, is_normal_channel,
    mtlx_image_config, configure_mtlx_normalmap_mikkt,
)
from . import debug_log
from . import fs_utils

@contextlib.contextmanager
def _usd_bake_progress(entry):
    if not hou.isUIAvailable():
        yield
        return
    from .ui_helpers import progress_dialog
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        from PySide2.QtWidgets import QApplication
    dialog = progress_dialog('Baking {} to USD…'.format(entry.name), 0,
                             hou.qt.mainWindow())
    dialog.setCancelButton(None)
    try:
        QApplication.processEvents()
        yield
    finally:
        dialog.close()
        dialog.deleteLater()

# asset_loader is UI-side only (imported by main_panel / asset_grid, never by
# hython render paths), so a module-level Qt import for the hydration worker is safe.
try:
    from PySide6.QtCore import QThread, Signal
    _PYSIDE6_AL = True
except ImportError:
    try:
        from PySide2.QtCore import QThread, Signal
        _PYSIDE6_AL = False
    except ImportError:
        class QThread:
            pass
        def Signal(*args, **kwargs):
            return None
        _PYSIDE6_AL = True


def preset_key_path(entry: AssetEntry) -> str:
    """Return the canonical file or directory path used as the preset storage key for *entry*."""
    if entry is None:
        return ''
    md = entry.metadata or {}
    file_path = md.get('file', '')
    if file_path:
        return os.path.normpath(file_path)
    if entry.folder_path:
        return os.path.normpath(os.path.join(entry.folder_path, _safe_node_name(entry.name) + '.asset'))
    return ''


def _stamp_and_apply_preset(entry: AssetEntry, nodes) -> None:
    """Stamp soul_asset_path on *nodes* and apply entry's selected_preset if non-default."""
    if entry is None or not nodes:
        return
    if not isinstance(nodes, (list, tuple, set)):
        nodes = [nodes]
    else:
        nodes = [n for n in nodes if n is not None]
    if not nodes:
        return
    key_path = preset_key_path(entry)
    if key_path:
        for n in nodes:
            with contextlib.suppress(Exception):
                n.setUserData('soul_asset_path', key_path)
    preset_name = (entry.metadata or {}).get('selected_preset', '')
    if not preset_name or preset_name == 'Default' or not key_path:
        return
    try:
        from soul_pipeline import material_presets
        preset_data = material_presets.get_asset_preset(key_path, preset_name)
        if preset_data:
            material_presets.apply_to_asset_nodes(nodes, preset_data)
    except Exception:
        pass


class _HydrateWorker(QThread):
    """Read online-only (cloud placeholder) files off the main thread to force
    the provider to materialize them before load — so a stalled/paused provider
    can never freeze the UI (Cancel stays responsive). Byte-level progress over
    the total, so a single huge file still advances smoothly."""

    # qint64: byte counts — Signal(int) is C++ int, and a >2 GiB batch overflows every emit
    progress = Signal('qint64', 'qint64')   # done_bytes, total_bytes

    def __init__(self, paths, total, parent=None):
        super().__init__(parent)
        self._paths = paths
        self._total = total
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        done = 0
        last = 0
        # throttle to ~200 emits over the whole job (or every 4 MB)
        step = max(self._total // 200, 1 << 22) if self._total else (1 << 22)
        for p in self._paths:
            if self._cancelled:
                return
            try:
                with open(p, 'rb') as f:
                    while True:
                        if self._cancelled:
                            return
                        chunk = f.read(1 << 20)
                        if not chunk:
                            break
                        done += len(chunk)
                        if done - last >= step:
                            last = done
                            self.progress.emit(done, self._total)
            except Exception:
                pass   # vanished / unreadable — the load surfaces it
        self.progress.emit(self._total, self._total)


_PULL_CHUNK = 8 * 1024 * 1024


class _PullAborted(Exception):
    pass


class _PullWorker(QThread):
    """NAS remote->local copies off the main thread (background pull queue).
    Remote sizes are stat'ed in run() so a slow NAS never blocks the UI at
    enqueue time; _pull_file's chunked atomic copy means cancel stops within one
    chunk and never leaves partials."""

    # qint64: byte counts — Signal(int) is C++ int, and a >2 GiB batch overflows every emit
    progress = Signal('qint64', 'qint64')   # done_bytes, total_bytes

    def __init__(self, jobs, pull_fn, parent=None):
        super().__init__(parent)
        self._jobs = jobs          # [(remote, local)]
        self._pull = pull_fn
        self._cancelled = False
        self.failed = []           # local destinations whose copy failed — the gesture must not wire up

    def cancel(self):
        self._cancelled = True

    def was_cancelled(self):
        return self._cancelled

    def run(self):
        sizes = []
        for remote, _ in self._jobs:
            try:
                sizes.append(os.lstat(remote).st_size)
            except OSError:
                sizes.append(0)
        total = sum(sizes)
        self.progress.emit(0, total)
        done = 0
        for (remote, local), size in zip(self._jobs, sizes):
            if self._cancelled:
                return
            start = done

            def _tick(n):
                nonlocal done
                done += n
                self.progress.emit(done, total)

            if not self._pull(remote, local, abort=lambda: self._cancelled, progress=_tick):
                self.failed.append(local)
            done = start + size
            self.progress.emit(done, total)


# Static-fallback env vars for path relativization. UI-configured library
# roots (AssetLoader._extra_roots, set via set_path_roots) are tried first;
# this list is the final fallback for paths that don't match any library root.
# Order matters: more specific roots (ASSETS ⊂ STUDIO) must come first.
_PATH_ENV_VARS = ['ASSETS', 'STUDIO', 'JOB']


# Matches _LOD<N> suffix in GLTF prim names (LOD0 has no suffix).
_GLTF_LOD_RE = re.compile(r'_LOD(\d+)$', re.IGNORECASE)

# Default per-format import chain settings.
_DEFAULT_IMPORT_SETTINGS = {
    'fbx': {
        'scale':        0.01,
        'attribdelete': True,
        'material_sop': False,
        'matchsize':    'none',
    },
    # Separate from 'fbx' so a static-prop matchsize override never leaks onto a character import.
    # Scale stays 1.0, not the static-fbx 0.01 cm->m default:
    # a rigged/animated character import should land at the source FBX's own scale.
    'fbx_rigged': {
        'scale':        1.0,
        'attribdelete': True,
        'material_sop': False,
        'matchsize':    'none',
    },
    'obj': {
        'scale':        0.01,
        'attribdelete': True,
        'material_sop': False,
        'matchsize':    'none',
    },
    'abc': {
        'scale':        0.01,
        'attribdelete': True,
        'material_sop': False,
        'matchsize':    'none',
    },
    'gltf': {
        'scale':        1.0,
        'attribdelete': True,
        'material_sop': False,
        'matchsize':    'none',
    },
    'glb': {
        'scale':        1.0,
        'attribdelete': True,
        'material_sop': False,
        'matchsize':    'none',
    },
    'usd': {
        'scale':        1.0,
        'attribdelete': False,
        'material_sop': False,
        'matchsize':    'none',
    },
    'usdc': {
        'scale':        1.0,
        'attribdelete': False,
        'material_sop': False,
        'matchsize':    'none',
    },
    'usda': {
        'scale':        1.0,
        'attribdelete': False,
        'material_sop': False,
        'matchsize':    'none',
    },
    'usdz': {
        'scale':        1.0,
        'attribdelete': False,
        'material_sop': False,
        'matchsize':    'none',
    },
    'vdb': {
        'scale':        1.0,
        'attribdelete': False,
        'material_sop': False,
        'matchsize':    'none',
    },
    # Native Houdini geometry caches — already authored in scene units, so unlike
    # fbx/obj/abc there's no source-format cm->m convention to compensate for.
    # No preference-tab card (_GEO_FORMATS in main_panel.py), so this scale can't
    # be user-overridden; without an explicit entry these fell through to the
    # 'fbx' 0.01 default and imported at 1/100th size (audit, 2026-08-27).
    'bgeo': {
        'scale':        1.0,
        'attribdelete': False,
        'material_sop': False,
        'matchsize':    'none',
    },
    'bgeo.sc': {
        'scale':        1.0,
        'attribdelete': False,
        'material_sop': False,
        'matchsize':    'none',
    },
    # Proxies carry their own baked shading — no material SOP/network needed.
    'rs': {
        'scale':        1.0,
        'attribdelete': False,
        'material_sop': False,
        'matchsize':    'none',
    },
    # Atlas entries piggyback on the model load path with a generated grid
    # as the carrier (no source mesh on disk). Scale = 1.0 because the
    # grid is already authored in metres.
    'atlas': {
        'scale':        1.0,
        'attribdelete': False,
        'material_sop': False,
        'matchsize':    'none',
    },
}

# Cargo bridge kits are Houdini-native scale (verified live: a real building's bbox is ~400m, not 4m) — gated by reader, not by the generic .bgeo extension, so other .bgeo assets keep their existing scale.
_CARGO_BRIDGE_READER = 'kb3d_cargo_bridge'


# VEX snippet for the instance-scatter wrangle — kept here as a
# module-level string so the dispatcher reproduces it verbatim. Generic
# name (no atlas-specific lock-in) so models can reuse it later.
_INSTANCE_VEX = r'''int piece_count = chi("piece_count_override") > 0 ? chi("piece_count_override") : max(1, nuniqueval(1, "primitive", "variant"));
int idx = 0;
int piece_mode = chi("piece_mode");
if (piece_mode == 0) {
    idx = int(rand(@ptnum * 73 + chi("seed_piece")) * piece_count);
} else if (piece_mode == 1) {
    idx = @ptnum % piece_count;
    if (chi("invert")) idx = (piece_count - 1) - idx;
}
i@variant = idx;

float pscale = chf("pscale_size");
if (chi("enable_random_pscale")) {
    float exponent = max(chf("pscale_exponent"), 0.001);
    float r = pow(rand(@ptnum * 137 + chi("seed_pscale")), exponent);
    pscale *= fit01(r, chf("pscale_min"), chf("pscale_max"));
}
f@pscale = pscale;

vector axis_table[] = {
    {1,0,0}, {0,1,0}, {0,0,1},
    {-1,0,0}, {0,-1,0}, {0,0,-1}
};
vector src_up = axis_table[chi("source_up")];

vector N = normalize(v@N);

matrix3 m_place = dihedral(src_up, N);

matrix m_user = ident();

float cone_deg = chf("cone_angle");
if (cone_deg > 0.001) {
    vector perp_a, perp_b;
    float nx = abs(N.x), ny = abs(N.y), nz = abs(N.z);
    if (nx <= ny && nx <= nz)      perp_a = normalize(cross(N, {1,0,0}));
    else if (ny <= nz)              perp_a = normalize(cross(N, {0,1,0}));
    else                            perp_a = normalize(cross(N, {0,0,1}));
    perp_b = cross(N, perp_a);

    float tilt_amt = rand(@ptnum * 311 + chi("seed_cone")) * cone_deg;
    float phi = rand(@ptnum * 419 + chi("seed_cone") + 1) * 360.0;
    vector tilt_axis = perp_a * cos(radians(phi)) + perp_b * sin(radians(phi));
    rotate(m_user, radians(tilt_amt), tilt_axis);
}

float rot_deg = fit01(rand(@ptnum * 211 + chi("seed_rot")),
                      chf("rot_min"), chf("rot_max")) + chf("offset_angle");
if (chi("lock_90")) rot_deg = rint(rot_deg / 90.0) * 90.0;
rotate(m_user, radians(rot_deg), N);

matrix3 m_final = m_place * (matrix3)m_user;
p@orient = quaternion(m_final);
'''


# Detail wrangle that writes a uniform `i@variant` attribute per prim,
# preferring (in order) `index` (atlas HDA), `class` (plant chain or
# pre-classified model), `name` (multi-mesh FBX convention — assigns a
# stable index per unique name), then 0 (single-mesh model fallback).
# copytopoints downstream uses `idattrib='variant'` to pick pieces.
_NORMALIZE_VARIANT_VEX = r'''int nprim = nprimitives(0);

if (hasprimattrib(0, "index")) {
    for (int i = 0; i < nprim; i++) {
        int v = int(prim(0, "index", i));
        setprimattrib(0, "variant", i, v, "set");
    }
} else if (hasprimattrib(0, "class")) {
    for (int i = 0; i < nprim; i++) {
        int v = int(prim(0, "class", i));
        setprimattrib(0, "variant", i, v, "set");
    }
} else if (hasprimattrib(0, "name")) {
    string seen[];
    for (int i = 0; i < nprim; i++) {
        string nm = prim(0, "name", i);
        int idx = find(seen, nm);
        if (idx < 0) { idx = len(seen); append(seen, nm); }
        setprimattrib(0, "variant", i, idx, "set");
    }
} else {
    int zero = 0;
    for (int i = 0; i < nprim; i++)
        setprimattrib(0, "variant", i, zero, "set");
}
'''

_NORMALIZE_SINGLE_VEX = r'''int nprim = nprimitives(0);
int zero = 0;
for (int i = 0; i < nprim; i++)
    setprimattrib(0, "variant", i, zero, "set");
'''

def _add_instance_wrangle_parms(wrangle):
    """Build the spare-parm hierarchy on the instance wrangle, matching
    the approved authoring layout exactly.

    Parms are inserted into the wrangle's existing
    "Generated Channel Parameters" folder (under Code) — that's where
    Houdini auto-organizes wrangle channel parms, and where the user
    laid them out in the reference setup.
    """
    ptg = wrangle.parmTemplateGroup()

    # Build the parm payload (folders + leaves) in the user's order
    sep = lambda i: hou.SeparatorParmTemplate('sep{}'.format(i))

    items = []
    items.append(sep(1))
    items.append(hou.IntParmTemplate(
        'piece_count_override', 'Variant Count', 1, default_value=(0,), min=0, max=256,
        help='When > 0, use this as the prototype count instead of reading nuniqueval from input 1. '
             'Set automatically for USD plants where no SOP geometry is wired to input 1.'))
    items.append(hou.MenuParmTemplate(
        'piece_mode', 'Piece Mode', ('0', '1'),
        ('Random', 'Step'), default_value=0,
        help='Random = independent rand per point. Step = cycle 0..N-1 in @ptnum order.'))
    items.append(hou.IntParmTemplate(
        'seed_piece', 'Seed (Pieces)', 1, default_value=(0,), min=0, max=999,
        disable_when='{ piece_mode != 0 }'))
    invert_pt = hou.ToggleParmTemplate(
        'invert', 'Invert', default_value=False,
        help='Reverse the Step cycle (only meaningful when Piece Mode = Step).',
        disable_when='{ piece_mode != 1 }')
    items.append(invert_pt)
    items.append(sep(2))

    # Pscale folder
    f_ps = hou.FolderParmTemplate('pscale_params', 'Pscale',
                                  folder_type=hou.folderType.Simple)
    f_ps.addParmTemplate(hou.FloatParmTemplate(
        'pscale_size', 'Pscale', 1, default_value=(1.0,), min=0.01, max=10.0))
    f_ps.addParmTemplate(hou.ToggleParmTemplate(
        'enable_random_pscale', 'Random Pscale', default_value=False))
    f_random = hou.FolderParmTemplate('rand_pscale_params', 'Random Parameters',
                                      folder_type=hou.folderType.Simple)
    rand_disable = '{ enable_random_pscale == 0 }'
    f_random.addParmTemplate(hou.FloatParmTemplate(
        'pscale_min', 'Size Min', 1, default_value=(0.5,), min=0.0, max=10.0,
        disable_when=rand_disable))
    f_random.addParmTemplate(hou.FloatParmTemplate(
        'pscale_max', 'Size Max', 1, default_value=(1.5,), min=0.0, max=10.0,
        disable_when=rand_disable))
    f_random.addParmTemplate(hou.FloatParmTemplate(
        'pscale_exponent', 'Size Exponent', 1, default_value=(1.0,), min=0.1, max=5.0,
        help='pow() shaping. 1=linear, 2=biased small, 0.5=biased large.',
        disable_when=rand_disable))
    f_random.addParmTemplate(hou.IntParmTemplate(
        'seed_pscale', 'Seed (Pscale)', 1, default_value=(0,), min=0, max=999,
        disable_when=rand_disable))
    f_ps.addParmTemplate(f_random)
    items.append(f_ps)
    items.append(sep(3))

    # Rotation folder
    f_rot = hou.FolderParmTemplate('rotation_params', 'Rotation',
                                   folder_type=hou.folderType.Simple)
    f_rot.addParmTemplate(hou.MenuParmTemplate(
        'source_up', 'Source Up',
        ('0', '1', '2', '3', '4', '5'),
        ('+X', '+Y', '+Z', '-X', '-Y', '-Z'),
        default_value=1,
        help='Axis of the source asset that should align to @N (the surface normal at the scatter point). Upright models/plants are typically +Y; atlas/card geometry is typically +Z (the card normal).'))
    f_rot.addParmTemplate(hou.FloatParmTemplate(
        'cone_angle', 'Cone Angle', 1, default_value=(0.0,), min=0.0, max=90.0,
        help='Random tilt half-angle (deg) around the base orientation.'))
    f_rot.addParmTemplate(hou.IntParmTemplate(
        'seed_cone', 'Seed (Cone)', 1, default_value=(0,), min=0, max=999,
        disable_when='{ cone_angle == 0 }'))
    f_rot.addParmTemplate(hou.FloatParmTemplate(
        'rot_min', 'Rotation Min', 1, default_value=(0.0,), min=0.0, max=360.0,
        disable_when='{ lock_90 == 1 }'))
    f_rot.addParmTemplate(hou.FloatParmTemplate(
        'rot_max', 'Rotation Max', 1, default_value=(360.0,), min=0.0, max=360.0,
        disable_when='{ lock_90 == 1 }'))
    f_rot.addParmTemplate(hou.FloatParmTemplate(
        'offset_angle', 'Offset Angle', 1, default_value=(0.0,), min=0.0, max=360.0,
        naming_scheme=hou.parmNamingScheme.Base1))
    f_rot.addParmTemplate(hou.ToggleParmTemplate(
        'lock_90', 'Snap to 90° Increments', default_value=False))
    f_rot.addParmTemplate(hou.IntParmTemplate(
        'seed_rot', 'Seed (Rotation)', 1, default_value=(0,), min=0, max=999))
    items.append(f_rot)
    items.append(sep(4))

    # Build a "Generated Channel Parameters" folder containing the items
    # in order, nested inside the wrangle's Code tab — placed *above*
    # the snippet editor (where Houdini's auto-channel folder lives by
    # convention) so the parms render before the VEX text field, not
    # after it.
    gcp = hou.FolderParmTemplate(
        'folder_generatedparms_snippet',
        'Generated Channel Parameters',
        folder_type=hou.folderType.Simple,
    )
    for it in items:
        gcp.addParmTemplate(it)

    snippet_pt = ptg.find('snippet')
    if snippet_pt is not None:
        ptg.insertBefore(snippet_pt, gcp)
    else:
        # Fall back: append at root if the wrangle has no snippet parm
        # (shouldn't happen on a stock attribwrangle).
        ptg.append(gcp)
    wrangle.setParmTemplateGroup(ptg)


_WIND_VEX = r'''float dir_amp = chf("wind_dir_amplitude");
float evo_amp = chf("wind_evo_amplitude");

if (dir_amp < 0.001 && evo_amp < 0.001) return;

vector N = normalize(v@N);

float freq  = chf("wind_frequency");
float speed = chf("wind_speed");
int   seed  = chi("wind_seed");
float t = f@Time - (($FSTART - 1) * @TimeInc);

matrix m_wind = ident();

if (dir_amp > 0.001) {
    vector wind_dir = chv("wind_direction");
    float wlen = length(wind_dir);
    if (wlen > 0.001) {
        wind_dir /= wlen;
        vector ax = cross(N, wind_dir);
        float axlen = length(ax);
        if (axlen > 0.001) {
            ax /= axlen;
            float n = noise(@P * freq + set(0, 0, t * speed) + seed);
            float angle = (n - 0.5) * 2.0 * dir_amp;
            rotate(m_wind, radians(angle), ax);
        }
    }
}

if (evo_amp > 0.001) {
    vector cn = curlnoise(@P * freq + set(t * speed, 0, 0) + seed);
    vector cn_perp = cn - dot(cn, N) * N;
    float axlen = length(cn_perp);
    if (axlen > 0.001) {
        cn_perp /= axlen;
        float angle = axlen * evo_amp;
        rotate(m_wind, radians(angle), cn_perp);
    }
}

matrix3 m_w = (matrix3)m_wind;
matrix3 m_existing = qconvert(p@orient);
p@orient = quaternion(m_existing * m_w);
'''


def _add_wind_wrangle_parms(wrangle):
    """Build the spare-parm hierarchy on the wind wrangle.

    Same insertion pattern as _add_instance_wrangle_parms: a
    "Generated Channel Parameters" Simple folder placed above the
    snippet editor.
    """
    ptg = wrangle.parmTemplateGroup()

    items = []
    items.append(hou.FloatParmTemplate(
        'wind_dir_amplitude', 'Directional Amplitude', 1,
        default_value=(0.0,), min=0.0, max=45.0,
        help='Degrees of directional sway toward Wind Direction. 0 = off.'))
    items.append(hou.FloatParmTemplate(
        'wind_direction', 'Wind Direction', 3,
        default_value=(1.0, 0.0, 0.0),
        help='World-space wind push direction.',
        disable_when='{ wind_dir_amplitude == 0 }'))
    items.append(hou.FloatParmTemplate(
        'wind_evo_amplitude', 'Evolution Amplitude', 1,
        default_value=(0.0,), min=0.0, max=45.0,
        help='Degrees of non-directional flutter. 0 = off.'))
    items.append(hou.SeparatorParmTemplate('wind_sep1'))
    items.append(hou.FloatParmTemplate(
        'wind_frequency', 'Frequency', 1,
        default_value=(0.5,), min=0.01, max=5.0,
        help='Spatial frequency of noise. Low = unison sway, high = chaotic.'))
    items.append(hou.FloatParmTemplate(
        'wind_speed', 'Speed', 1,
        default_value=(1.0,), min=0.0, max=10.0,
        help='Time multiplier for noise evolution.'))
    items.append(hou.IntParmTemplate(
        'wind_seed', 'Seed', 1,
        default_value=(0,), min=0, max=999))

    gcp = hou.FolderParmTemplate(
        'folder_generatedparms_snippet',
        'Generated Channel Parameters',
        folder_type=hou.folderType.Simple,
    )
    for it in items:
        gcp.addParmTemplate(it)

    snippet_pt = ptg.find('snippet')
    if snippet_pt is not None:
        ptg.insertBefore(snippet_pt, gcp)
    else:
        ptg.append(gcp)
    wrangle.setParmTemplateGroup(ptg)


# Single animated .abc: abcframe is the archive's TIME (seconds), read via
# alembicTimeRange (timeline-independent). Start Frame is user-facing FRAMES; the
# snippet converts it to a start time (arc_frame is the archive's first frame).
_INSTANCE_TIME_OFFSET_VEX = r'''float arc_start = {arc_start};
float span      = {span};
int   arc_frame = {arc_start_frame};
float sf_sec = clamp(arc_start + float(chi("start_frame") - arc_frame) * @TimeInc,
                     arc_start, arc_start + span);
float play_span = arc_start + span - sf_sec;
int mode = chi("offset_mode");
float abcf;
if (mode == 2) {
    float factor = clamp(point(0, chs("offset_attrib"), @primnum), 0.0, 1.0);
    abcf = sf_sec + factor * play_span;
} else {
    float t = @Time - (chi("scene_start") - 1) * @TimeInc;
    float spread = chf("time_offset");
    float offset;
    if (mode == 0) {
        offset = rand(@primnum + chi("offset_seed") * 7919) * spread;
    } else {
        float ramp_pos = 0.0;
        if (@numprim > 1) {
            ramp_pos = float(@primnum) / float(@numprim - 1);
        }
        offset = chramp("offset_remap", ramp_pos) * spread;
    }
    float phase = t - offset * @TimeInc;
    if (phase < 0.0) {
        abcf = sf_sec;
    } else if (chi("loop") && play_span > 0) {
        abcf = sf_sec + (phase % play_span);
    } else {
        abcf = clamp(sf_sec + phase, sf_sec, arc_start + span);
    }
}
setprimintrinsic(0, "abcframe", @primnum, abcf);
'''


# Bare-points instancefile retime for a .bgeo/.bgeo.sc/.rs SEQUENCE: each scattered
# point loads its own frame via s@instancefile (no copytopoints). Start Frame (sf) is
# the playback base; the per-copy Spread is a delay; Loop wraps [sf,end] vs holds.
_INSTANCE_INSTANCEFILE_VEX = r'''int start = {start};
int end   = {end};
int sf = clamp(chi("start_frame"), start, end);
int span = end - sf + 1;
int mode = chi("offset_mode");
int frame;
if (mode == 2) {
    float factor = clamp(point(0, chs("offset_attrib"), @ptnum), 0.0, 1.0);
    frame = sf + int(rint(factor * float(span - 1)));
} else {
    float f = @Frame - chi("scene_start");
    float spread = chf("time_offset");
    float offset;
    if (mode == 0) {
        offset = rand(@ptnum + chi("offset_seed") * 7919) * spread;
    } else {
        float ramp_pos = 0.0;
        if (@numpt > 1) {
            ramp_pos = float(@ptnum) / float(@numpt - 1);
        }
        offset = chramp("offset_remap", ramp_pos) * spread;
    }
    float phase = f - offset;
    if (phase < 0.0) {
        frame = sf;
    } else if (chi("loop")) {
        frame = sf + int(rint(phase)) % span;
    } else {
        frame = int(rint(clamp(float(sf) + phase, float(sf), float(end))));
    }
}
s@instancefile = sprintf(chs("seq_pattern"), frame);
string mat = chs("material_path");
if (mat != "") {
    s@shop_materialpath = mat;
}
'''


# .abc SEQUENCE on copytopoints: same model as the bare-points path, retiming the
# Packed Disk Sequence `index` intrinsic (0-based) instead of writing a file path.
_INSTANCE_INDEX_OFFSET_VEX = r'''int start = {start};
int end   = {end};
int sf = clamp(chi("start_frame"), start, end);
int span = end - sf + 1;
int mode = chi("offset_mode");
int frame;
if (mode == 2) {
    float factor = clamp(point(0, chs("offset_attrib"), @primnum), 0.0, 1.0);
    frame = sf + int(rint(factor * float(span - 1)));
} else {
    float f = @Frame - chi("scene_start");
    float spread = chf("time_offset");
    float offset;
    if (mode == 0) {
        offset = rand(@primnum + chi("offset_seed") * 7919) * spread;
    } else {
        float ramp_pos = 0.0;
        if (@numprim > 1) {
            ramp_pos = float(@primnum) / float(@numprim - 1);
        }
        offset = chramp("offset_remap", ramp_pos) * spread;
    }
    float phase = f - offset;
    if (phase < 0.0) {
        frame = sf;
    } else if (chi("loop")) {
        frame = sf + int(rint(phase)) % span;
    } else {
        frame = int(rint(clamp(float(sf) + phase, float(sf), float(end))));
    }
}
setprimintrinsic(0, "index", @primnum, frame - start);
'''


def _seq_printf_pattern(template):
    """`$F`/`$F4` frame token in a sequence path -> a printf `%d`/`%04d` token so a
    per-point wrangle can sprintf the offset frame in. Mirrors the frame token
    _is_template recognises; padding is preserved so the result matches the same
    frames on disk Houdini's own $F expansion would. `$FF` and env vars untouched."""
    return re.sub(r'\$F(?![A-Za-z_])(\d*)',
                  lambda m: '%0{}d'.format(m.group(1)) if m.group(1) else '%d',
                  template)


def _instance_material_path(parent, all_new_sops):
    """(primary shop_materialpath, number of assigned slots) from the source
    Material SOP, for the instance points to reuse — ('', 0) if none.

    The copytopoints path rode every material in on the packed prim; bare
    instancefile points can carry only ONE (s@shop_materialpath applies to the
    whole loaded file), so a multi-material source returns >1 slots and the
    caller warns while applying the primary. Matched by type, not the literal
    name 'material': importing into an active network that already has a
    'material' node makes the source SOP 'material1'."""
    for n in all_new_sops:
        if n is not None and n.type().name() == 'material':
            num = n.parm('num_materials')
            count = int(num.eval()) if num is not None else 1
            slots = []
            for i in range(1, max(count, 1) + 1):
                p = n.parm('shop_materialpath{}'.format(i))
                if p is not None and p.eval():
                    # The slot is relative to the Material SOP (the SoulAssetLib default);
                    # resolve to an ABSOLUTE path so it still points at the material
                    # from the sibling wrangle and the OBJ, which sit at other depths.
                    raw = p.eval()
                    tgt = n.node(raw)
                    slots.append(tgt.path() if tgt is not None else raw)
            if slots:
                return slots[0], len(slots)
    return '', 0


def _offset_parm_items():
    """Shared controls for the packed-prim time-offset wrangle and the bare-points
    instancefile wrangle. Start Frame is a global playback start (frames, even for
    single .abc where the snippet converts it to seconds); Spread staggers copies."""
    return [
        hou.IntParmTemplate(
            'start_frame', 'Start Frame', 1, default_value=(1,),
            help='The sequence frame every copy starts on before the per-copy Spread '
                 '(playback anchors here at $FSTART). Raise it to skip preroll / start '
                 'partway. Defaults to the sequence’s first frame.'),
        hou.MenuParmTemplate(
            'offset_mode', 'Spread Mode', ('0', '1', '2'),
            menu_labels=('Random', 'Step', 'Attribute'), default_value=0,
            help='Random: seeded per-copy spread. Step: spread ramped by copy index '
                 '(a wave). Attribute: frame set directly by a point attribute (0-1).'),
        hou.FloatParmTemplate(
            'time_offset', 'Spread', 1, default_value=(0.0,), min=0.0, max=48.0,
            disable_when='{ offset_mode == 2 }',
            help='Max frames of stagger across copies. 0 = every copy in lockstep.'),
        hou.ToggleParmTemplate(
            'loop', 'Loop', default_value=False,
            disable_when='{ offset_mode == 2 }',
            help='Wrap the animation so instances stay spread across the whole range '
                 'at every frame (a looping cycle). Off: each copy plays once and '
                 'holds on the last frame.'),
        hou.IntParmTemplate(
            'offset_seed', 'Seed', 1, default_value=(0,), min=0, max=999,
            disable_when='{ offset_mode != 0 }'),
        hou.RampParmTemplate(
            'offset_remap', 'Offset Remap', hou.rampParmType.Float,
            default_basis=hou.rampBasis.Linear,
            disable_when='{ offset_mode != 1 }',
            help='Step only: remaps the linear index ramp (0-1 across copies) that '
                 'scales the offset, to shape how the stagger spreads. Default '
                 'linear = an even ramp.'),
        hou.StringParmTemplate(
            'offset_attrib', 'Offset Attribute', 1, default_value=('factor',),
            disable_when='{ offset_mode != 2 }',
            help="Point attribute (0-1) to scale the offset by. Missing attribute "
                 "reads as 0 - same timing for every copy."),
    ]


def _scene_start_parm():
    """Hidden parm both offset wrangles read to normalize onto the scene playback
    start; the builder sets it to the live `$FSTART` expression."""
    return hou.IntParmTemplate('scene_start', 'Scene Start', 1, default_value=(1,),
                               is_hidden=True)


def _install_generated_parms(wrangle, items):
    ptg = wrangle.parmTemplateGroup()
    gcp = hou.FolderParmTemplate('folder_generatedparms_snippet',
                                 'Generated Channel Parameters',
                                 folder_type=hou.folderType.Simple)
    for it in items:
        gcp.addParmTemplate(it)
    snippet_pt = ptg.find('snippet')
    if snippet_pt is not None:
        ptg.insertBefore(snippet_pt, gcp)
    else:
        ptg.append(gcp)
    wrangle.setParmTemplateGroup(ptg)


def _add_time_offset_wrangle_parms(wrangle):
    """Spare-parm hierarchy on the per-instance time-offset wrangle — same
    Generated-Channel-Parameters pattern as _add_wind_wrangle_parms. The archive
    time range is baked into the snippet; the user dials only Mode / Offset / Seed
    / Remap."""
    _install_generated_parms(wrangle, _offset_parm_items() + [_scene_start_parm()])


def _add_instancefile_wrangle_parms(wrangle):
    """Bare-points instancefile wrangle parms: the sequence path template plus the
    same Offset Mode/Offset/Seed/Attribute controls as the packed retime, and the
    material every instance point carries."""
    items = ([
        hou.StringParmTemplate(
            'seq_pattern', 'Sequence', 1, default_value=('',),
            help='Frame-numbered sequence each point loads via s@instancefile. The '
                 '%d/%04d token is replaced per point with its offset frame.'),
    ] + _offset_parm_items() + [
        hou.StringParmTemplate(
            'material_path', 'Material', 1, default_value=('',),
            string_type=hou.stringParmType.NodeReference,
            help='Material assigned to every instance point (s@shop_materialpath). '
                 'Karma and Redshift honour it; Octane instancefile uses the object '
                 'material instead.'),
        _scene_start_parm(),
    ])
    _install_generated_parms(wrangle, items)


_OFFSET_BUCKET_VEX = r'''int mode = chi("mode");
int timeVar = max(1, chi("timing_variants"));
int bucket = 0;

if (mode == 0) {
    bucket = int(rand(i@id + ch("rand_seed")) * timeVar);
} else if (mode == 1) {
    int count = max(1, npoints(0));
    bucket = clamp(int(float(i@id) * float(timeVar) / float(count)), 0, timeVar - 1);
} else if (mode == 2) {
    vector sample_pos = @P * ch("noise_frequency") + chv("noise_offset");
    float n = noise(sample_pos);
    n = clamp((n - 0.5) * ch("noise_contrast") + 0.5, 0.0, 1.0);
    bucket = clamp(int(n * float(timeVar)), 0, timeVar - 1);
} else if (mode == 3) {
    float custom = point(0, chs("custom_attribute"), @ptnum);
    bucket = clamp(int(clamp(custom, 0.0, 1.0) * timeVar), 0, timeVar - 1);
}

float t = float(bucket) / float(max(1, timeVar - 1));
if (mode == 1) {
    t = clamp(chramp("step_remap", t), 0.0, 1.0);
}

float spread = t * ch("timing_spread");
float base_offset = ch("loop_start");

if (chi("stagger_starts") == 0) {
    f@frameoffset = base_offset - spread;
} else {
    f@frameoffset = base_offset + spread;
}

if (chi("use_whole_frames")) {
    f@frameoffset = rint(f@frameoffset);
}
'''


def _add_offset_bucket_wrangle_parms(wrangle, spans=None, scatter_wrangle=None):
    items = [
        hou.IntParmTemplate(
            'mode', 'Mode', 1, default_value=(0,),
            menu_items=('0', '1', '2', '3'),
            menu_labels=('Random', 'Step', 'Noise', 'Custom')),
        hou.FloatParmTemplate('loop_start', 'Loop Start', 1,
                             default_value=(0.0,), min=0, max=50),
        hou.FloatParmTemplate('timing_spread', 'Timing Spread', 1,
                             default_value=(24.0,), min=0, max=50),
        hou.IntParmTemplate(
            'timing_variants', 'Timing Variants', 1, default_value=(24,),
            min=1, max=128),
        hou.ToggleParmTemplate('stagger_starts', 'Stagger Starts', default_value=False),
        hou.ToggleParmTemplate('use_whole_frames', 'Use Whole Frames', default_value=True),
        hou.SeparatorParmTemplate('sepparm'),
        hou.FloatParmTemplate('rand_seed', 'Seed', 1, default_value=(0.0,)),
        hou.RampParmTemplate('step_remap', 'Step Remap', hou.rampParmType.Float,
                            default_value=2),
        hou.FloatParmTemplate('noise_frequency', 'Noise Frequency', 1,
                             default_value=(1.0,)),
        hou.FloatParmTemplate('noise_offset', 'Noise Offset', 3,
                             default_value=(0.0, 0.0, 0.0), min=0, max=1),
        hou.FloatParmTemplate('noise_contrast', 'Noise Contrast', 1,
                             default_value=(1.0,)),
        hou.StringParmTemplate('custom_attribute', 'Custom Attribute', 1,
                              default_value=('animAttrib',)),
    ]
    modes = {'rand_seed': 0, 'step_remap': 1, 'noise_frequency': 2,
             'noise_offset': 2, 'noise_contrast': 2, 'custom_attribute': 3}
    for item in items:
        if item.name() in modes:
            condition = '{{ mode != {} }}'.format(modes[item.name()])
            item.setConditional(hou.parmCondType.DisableWhen, condition)
            item.setConditional(hou.parmCondType.HideWhen, condition)
    if spans is not None:
        items.extend(hou.IntParmTemplate(name, name, 1, is_hidden=True)
                     for name in ('piece_mode_ref', 'seed_piece_ref',
                                  'invert_ref', 'piece_count_ref'))
    _install_generated_parms(wrangle, items)
    entries = []
    for entry in wrangle.parmTemplateGroup().entries():
        if entry.name() == 'folder1' and entry.type() == hou.parmTemplateType.Folder:
            entries.extend(entry.parmTemplates())
        else:
            entries.append(entry)
    wrangle.setParmTemplateGroup(hou.ParmTemplateGroup(entries))
    wrangle.parm('step_remap').set(hou.Ramp(
        (hou.rampBasis.Linear, hou.rampBasis.Linear), (0.0, 1.0), (0.0, 1.0)))
    if spans is not None:
        _link_piece_ref_parms(wrangle, scatter_wrangle)


_OFFSET_BUCKET_MERGED_TEMPLATE = _OFFSET_BUCKET_VEX.replace(
    'float spread = t * ch("timing_spread");', r'''float spans[] = {__SPANS__};
int piece_count = chi("piece_count_ref");
if (piece_count < 1) piece_count = len(spans);
int idx = 0;
int piece_mode = chi("piece_mode_ref");
if (piece_mode == 0) {
    idx = int(rand(i@id * 73 + chi("seed_piece_ref")) * piece_count);
} else if (piece_mode == 1) {
    idx = i@id % piece_count;
    if (chi("invert_ref")) idx = (piece_count - 1) - idx;
}
idx = min(max(idx, 0), len(spans) - 1);
float spread = t * ch("timing_spread") * spans[idx] / __MAX_SPAN__;
'''.rstrip())


def _merged_bucket_vex(spans):
    return _OFFSET_BUCKET_MERGED_TEMPLATE.replace(
        '__SPANS__', ', '.join('%g' % float(s) for s in spans)).replace(
        '__MAX_SPAN__', '%g' % max(1.0, max(spans)))


def _rel_node_path(target, frm):
    t, f = target.path().split('/'), frm.path().split('/')
    i = 0
    while i < min(len(t), len(f)) and t[i] == f[i]:
        i += 1
    return '/'.join(['..'] * (len(f) - i) + t[i:])


def _link_piece_ref_parms(wrangle, scatter_wrangle):
    """Hidden spares carrying HScript ch() channel references to the scatter
    wrangle's piece parms, on RELATIVE node paths. Tracked refs survive a
    rename (Houdini rewrites the string — measured) AND a block copy
    (hou.copyNodesTo keeps the string, so the copy resolves to ITS OWN scatter
    — measured by perturbation). Absolute refs survive rename but NOT copy:
    the copy keeps reading the source crowd. A literal VEX path is neither."""
    rel = _rel_node_path(scatter_wrangle, wrangle)
    for ref, src in (('piece_mode_ref', 'piece_mode'), ('seed_piece_ref', 'seed_piece'),
                     ('invert_ref', 'invert'), ('piece_count_ref', 'piece_count_override')):
        wrangle.parm(ref).setExpression('ch("{}/{}")'.format(rel, src),
                                        hou.exprLanguage.Hscript)


def _anim_retime_intrinsic(entry, file_path):
    """The packed-prim frame intrinsic that per-copy-retimes this source, or ''.

    ``.bgeo``/``.bgeo.sc`` SEQUENCE -> ``instancefile``: the chain scatters
    bare points that each load their own frame via ``s@instancefile``.
    A ``.abc`` SEQUENCE -> ``index``: it stays on copytopoints and
    retimes the Packed Disk Sequence's ``index`` intrinsic (instancefile reloads a
    whole archive per point per frame — too slow for abc). A single animated ``.abc``
    -> ``abcframe`` (AlembicRef time, copytopoints). Everything else -> '' (no retime)."""
    fp = (file_path or '').lower()
    is_seq = bool(entry.metadata.get('is_sequence'))
    if is_seq and fp.endswith(('.bgeo', '.bgeo.sc')):
        return 'instancefile'
    if is_seq and fp.endswith('.abc'):
        return 'index'
    if fp.endswith('.abc'):
        return 'abcframe'
    return ''


def _retime_intrinsic_at(proto_node, intrinsic, frame):
    try:
        prims = proto_node.geometryAtFrame(frame).prims()
        return prims[0].intrinsicValue(intrinsic) if prims else 0.0
    except Exception:
        return 0.0


def _retime_clamp_range(proto_node, intrinsic, frames):
    """``(min, max)`` of *intrinsic* on *proto_node* at the animation's start/end
    *frames*, read via ``geometryAtFrame`` so the global frame is untouched.
    These bounds clamp an offset copy to the source's real range."""
    a = _retime_intrinsic_at(proto_node, intrinsic, frames[0])
    b = _retime_intrinsic_at(proto_node, intrinsic, frames[1])
    return (min(a, b), max(a, b))


def _abc_time_range(source_node, resolved_path):
    """``(archive first-sample time, duration)`` in SECONDS for a single animated
    ``.abc``, read from the archive itself so it's independent of where the archive
    sits on the scene timeline. ``(0.0, 0.0)`` if the archive can't be read — the
    caller then falls back to a scene-frame measure."""
    path = ''
    try:
        fp = source_node.parm('fileName') or source_node.parm('filename')
        path = fp.eval() if fp is not None else ''
    except Exception:
        path = ''
    if not path:
        path = hou.text.expandString(resolved_path or '')
    try:
        import _alembic_hom_extensions as _abc
        a, b = _abc.alembicTimeRange(path)
        return float(a), max(0.0, float(b) - float(a))
    except Exception:
        return 0.0, 0.0


_lone_abc_range_cache: dict = {}
_lone_abc_motion_cache: dict = {}
_ABC_MOTION_SAMPLE_COUNT = 5
_ABC_MOTION_MAX_SHAPES = 64
_ABC_MOTION_MAX_OBJECTS = 256


def _lone_abc_frame_range(src_abs: str):
    """``(start, end)`` integer frames for a single, non-`$F`-sequence ``.abc``
    with a positive authored span, read from its own time samples via
    ``alembicTimeRange`` — ``None`` for no reported duration or a read failure.
    Converts via ``hou.fps()``: no per-archive rate
    lookup exists anywhere in this codebase for `.abc` (same accepted risk as
    the instance-retime feature's use of the same call). Known limitation,
    measured 2026-08-29: this reports the archive's AUTHORED sample span, not the
    window over which anything actually moves — a single animated object, and even
    a wholly static one, both report the full exported range. Nothing to do with
    mixing objects (the earlier framing) and there is no per-object variant of the
    call to reach for. Measured 2026-08-31: no padded archive exists among all
    real `.abc` content on this machine (no vendor library tree ships `.abc` at
    all — KB3D is USD-only), and `None` from the call coincided with genuinely
    static content on every real archive measured. Re-run
    ``tools/abc_motion_window.py`` on the first real padded vendor archive to
    re-decide.

    Memoized by ``(path, mtime)`` (mirrors ``usd_catalog._piece_cache``) so a
    freshness check doesn't reopen the archive every time it's asked."""
    try:
        key = (src_abs, os.path.getmtime(src_abs))
    except OSError:
        return None
    if key in _lone_abc_range_cache:
        return _lone_abc_range_cache[key]
    result = None
    try:
        import _alembic_hom_extensions as _abc
        a, b = _abc.alembicTimeRange(hou.text.expandString(src_abs))
        if b - a > 0.0:
            fps = hou.fps()
            # Alembic SOP samples at frame / fps, unlike Houdini timeline time.
            result = int(round(a * fps)), int(round(b * fps))
    except Exception:
        result = None
    _lone_abc_range_cache[key] = result
    return result


def _lone_abc_has_motion(src_abs: str) -> bool:
    """Whether bounded Alembic bbox sampling finds motion in a lone archive."""
    try:
        key = (src_abs, os.path.getmtime(src_abs))
    except OSError:
        return False
    if key in _lone_abc_motion_cache:
        return _lone_abc_motion_cache[key]
    result = False
    try:
        import _alembic_hom_extensions as _abc
        path = hou.text.expandString(src_abs)
        start, end = _abc.alembicTimeRange(path)
        if end > start:
            step = (end - start) / float(_ABC_MOTION_SAMPLE_COUNT - 1)
            samples = [start + step * i for i in range(_ABC_MOTION_SAMPLE_COUNT)]
            menu = _abc.alembicGetObjectPathListForMenu(path)
            object_paths = dict.fromkeys(menu[::2])
            shape_count = 0
            for object_index, object_path in enumerate(object_paths):
                if object_index >= _ABC_MOTION_MAX_OBJECTS:
                    break
                first = _abc.alembicBoundingBox(path, object_path, samples[0])
                if first is None:
                    continue
                shape_count += 1
                boxes = [first[0]]
                for sample in samples[1:]:
                    bbox = _abc.alembicBoundingBox(path, object_path, sample)
                    boxes.append(bbox[0] if bbox is not None else None)
                if any(box != boxes[0] for box in boxes[1:]):
                    result = True
                    break
                if shape_count >= _ABC_MOTION_MAX_SHAPES:
                    break
    except Exception:
        return False
    _lone_abc_motion_cache[key] = result
    return result


def _effective_bake_frame_range(entry: AssetEntry, src_abs: str):
    """The ``frame_range`` a USD bake should animate over: the scanned `$F`-
    sequence range when *entry* is one, else a lone animated ``.abc``'s own
    native range (see :func:`_lone_abc_frame_range`), else ``None`` (static
    bake) — the single place every ``build_component``/``build_sopcreate``
    call site should get this from."""
    if entry.metadata.get('is_sequence'):
        return entry.metadata.get('frame_range')
    if os.path.splitext(src_abs)[1].lower() == '.abc':
        return _lone_abc_frame_range(src_abs)
    return None


# Channels that carry non-colour (linear/raw) data.
_DATA_CHANNELS = {
    'normal', 'normalgl', 'normaldx', 'nrm', 'nor', 'nrml', 'norm', 'normalmap', 'normal_map',
    'bump', 'bmp', 'height', 'hgt',
    'roughness', 'rough', 'rgh',
    'metalness', 'metallic', 'metal', 'met',
    'ao', 'ambientocclusion', 'ambient_occlusion', 'occlusion', 'occ',
    'arm', 'orm', 'rma', 'mr', 'mr_packed', 'roughness_ort', 'ort', 'puzzlematte',
    'cavity', 'cav', 'thickness', 'thick', 'thk', 'curvature', 'curv',
    'transmission', 'trans', 'scatteringweight',
    'opacity', 'alpha', 'transparency', 'mask', 'msk', 'cutout',
    'displacement', 'disp', 'dp',
    'glossiness', 'gloss', 'gls',
    'specular', 'spec', 'spc', 'specularlevel', 'speclevel', 'specularweight',
    'sheenopacity', 'sheenweight', 'sheenopac', 'sheenroughness', 'sheenrough',
    'coatweight', 'coatroughness', 'fuzzroughness', 'fuzzweight',
    'anisotropyangle', 'anisotropyrotation', 'anisorotation', 'anisoangle',
    'anisotropylevel', 'anisotropy', 'aniso', 'anisolevel',
}
# Channels that carry colour (sRGB) data.
_COLOR_CHANNELS = {
    'basecolor', 'base_color', 'basecol', 'albedo', 'diffuse', 'diff', 'color', 'col', 'bc',
    'emissive', 'emission', 'emit', 'glow', 'translucency', 'sss', 'subsurface',
    'sheencolor', 'sheen', 'coatcolor', 'coat_color',
}


def _detect_channel(entry) -> str:
    """Return a lower-case channel keyword from the entry name or its file path.

    Maps-mode entries are named 'AssetName — channel'; plain texture entries
    are parsed by scanning tokens from the filename stem (skipping resolution /
    UDIM suffixes like _4k or _1001) and falling back to the last token.
    """
    if entry is None:
        return ''
    stamped = (entry.metadata or {}).get('channel')
    if stamped:
        return str(stamped).lower()
    em = ' \u2014 '   # em-dash separator injected by _build_flat_entries
    if em in (entry.name or ''):
        return entry.name.split(em)[-1].strip().lower()
    file_path = (entry.metadata or {}).get('file', '')
    if file_path:
        inferred = detect_channel_from_path(file_path)
        if inferred:
            return inferred
        stem = os.path.splitext(os.path.basename(file_path))[0]
        tokens = re.split(r'[_\-\s]+', stem)
        if tokens:
            return tokens[-1].lower()
    return ''


def _is_data_channel(channel: str, file_path: str) -> bool:
    """Return True when the texture contains non-colour (raw/linear) data."""
    # Container first on purpose: a scene-linear .exr/.hdr/.tx must stay Raw, never sRGB.
    if os.path.splitext(file_path)[1].lower() in ('.exr', '.hdr', '.tx'):
        return True
    if channel in _DATA_CHANNELS:
        return True
    if channel in _COLOR_CHANNELS:
        return False
    return False   # unknown → assume colour


def _safe_node_name(raw: str) -> str:
    """Houdini-safe node name from a display name: non-word chars → '_', then
    collapse runs and trim. A leading digit is prefixed with '_' because Houdini
    node names cannot begin with a number."""
    name = re.sub(r'_+', '_', re.sub(r'[^A-Za-z0-9_]', '_', raw)).strip('_') or 'asset'
    return '_' + name if name[:1].isdigit() else name


def _usd_safe_name(raw: str) -> str:
    """A Houdini-safe node name that is also a valid USD prim name.

    `hou.lop.makeValidPrimPath` REPLACES a leading digit rather than escaping it
    ('2K Metal' -> '_K_Metal', silently losing the 2) and that is exactly what
    materiallibrary authors — so pre-underscore and the name survives whole."""
    name = _safe_node_name(raw)
    return '_' + name if name[:1].isdigit() else name


def _is_usd_file(path: str) -> bool:
    return geo_ext_split(path or '')[1] in ('.usd', '.usda', '.usdc', '.usdz')


def _is_usd_compose_node(node) -> bool:
    """A ``reference``/``sublayer`` LOP — the compose nodes a USD drop can swap
    a file into. Compared unversioned (H22 ships ``reference::2.0``)."""
    try:
        name = node.type().name()
    except Exception:
        return False
    return name.startswith('reference') or name.startswith('sublayer')


def _pattern_still_resolves(stage, pattern) -> bool:
    """Whether a collection's authored include pattern still names something on
    *stage*. The patterns this side authors are literal prim paths, with a
    trailing ``/*`` as the only wildcard, so existence (plus a child for that
    form) answers it without walking a stage that can hold millions of prims."""
    tokens = (pattern or '').split()
    if not tokens:
        return True
    for token in tokens:
        wildcard = token.endswith('/*')
        path = token[:-2] if wildcard else token
        if not path or '*' in path or '?' in path:
            return True   # a shape this side never authors — assume live rather than cry wolf
        try:
            prim = stage.GetPrimAtPath(path)
            if prim and prim.IsValid() and (not wildcard or prim.GetChildren()):
                return True
        except Exception:
            return True
    return False


def _downstream_nodes(node):
    """Every node fed by *node*, breadth-first, cycle-guarded."""
    found = []
    seen = {node}
    queue = [conn.outputNode() for conn in node.outputConnections()]
    while queue:
        out = queue.pop(0)
        if out is None or out in seen:
            continue
        seen.add(out)
        found.append(out)
        queue.extend(conn.outputNode() for conn in out.outputConnections())
    return found


def _downstream_pattern_parms(node):
    """(node, parm) for every SoulAssetLib-authored prim-path pattern fed by *node*: a
    collection's include pattern, or the ``protopattern`` of a native
    ``scatterinstances``/``pointinstancer`` (the classic route rides
    ``%collection`` and is left alone). Both are keyed to the compose node's
    root, so both stop matching when that root is renamed — and a non-matching
    pattern authors ZERO prototypes silently."""
    pairs = []
    for down in _downstream_nodes(node):
        try:
            kind = down.type().name()
        except Exception:
            continue
        if kind.startswith('collection'):
            wanted = lambda name: name.startswith('includepattern')
        elif kind.startswith('scatterinstances') or kind.startswith('pointinstancer'):
            wanted = lambda name: name == 'protopattern'
        else:
            continue
        for parm in down.parms():
            if wanted(parm.name()):
                pairs.append((down, parm))
    return pairs


def _selected_compose_node(net):
    """The first selected ``reference``/``sublayer`` LOP inside *net*.

    Not ``AssetLoader._get_selected_lop_target``: that is material-assign shaped,
    needing a resolvable primpath whose prim is live on the stage, so it rejects a
    sublayer and a reference whose prim path is still empty — both good swap
    targets.
    """
    try:
        for node in hou.selectedNodes():
            if node.parent() == net and _is_usd_compose_node(node):
                return node
    except Exception:
        pass
    return None


def _swap_target_node(pane, net, net_pos):
    """The compose node a USD drop replaces: the one under the cursor in the
    drop's own network, else a selected one there, else None (build a node)."""
    node = _network_node_at_cursor(pane, net_pos)
    if node is not None and node.parent() == net and _is_usd_compose_node(node):
        return node
    return _selected_compose_node(net)


def _parm_field_swap_target(screen_pos):
    """The compose node whose parameter panel a drop is on, or None. Resolved
    from the field's OWN pane, never the active editor: a Parameter pane can be
    pointed at a different LOP network than the editor is showing, and the drop
    belongs to the node in front of the user. No fallback to the cursor or
    selection rules — a drop aimed at some other node's panel must not
    silently retarget a selected reference."""
    if screen_pos is None or not _parm_field_drop_at_screen(screen_pos):
        return None
    node = _parm_drop_target_node(screen_pos)
    return node if node is not None and _is_usd_compose_node(node) else None


def _parm_dialog_at(pane) -> bool:
    """Whether a network editor's parameter dialog (the ``p`` popup) is open
    under the cursor in *pane* — a parm field Houdini fills natively, so a drop
    there must reach it rather than be consumed by us. The pane answers this
    itself: with the dialog shown, positions inside it fall outside the network
    view, and ``showparmdialog`` is the pref the ``p`` hotkey toggles (Houdini's
    own ``findParmDialog`` reads the same one; H20.5 has no accessor for it)."""
    if pane is None:
        return False
    try:
        if pane.getPref('showparmdialog') != '1':
            return False
        return not pane.isPosInside(
            pane.posToScreen(pane.cursorPosition(False)), True)
    except Exception:
        return False


def _parm_field_drop_at_screen(screen_pos) -> bool:
    """Whether a drop point is on a parameter field: the ``p`` popup inside a
    network editor, or a Parameter pane. Both draw their fields in GL, so
    neither has a widget behind it and the drag reaches Houdini only by
    delivery. What the drop interceptor needs, before a pane is resolved for
    the load — hence geometry, not the pane resolved for the drop."""
    if _parm_dialog_at(_network_editor_at_screen(screen_pos)):
        return True
    try:
        x, y = screen_pos
        tabs = list(hou.ui.floatingPaneTabs()) + list(hou.ui.paneTabs())
        for pane in tabs:
            try:
                if pane.type() != hou.paneTabType.Parm:
                    continue
                if hasattr(pane, 'isCurrentTab') and not pane.isCurrentTab():
                    continue
                box = pane.qtScreenGeometry()
                if (box.x() <= x <= box.x() + box.width()
                        and box.y() <= y <= box.y() + box.height()):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _renamed_prim(old_prim, new_prim, token) -> str:
    """*token* moved onto *new_prim*, or unchanged. Only the destination-root
    shapes a compose node's own name produces move — anything deeper names
    structure INSIDE the file, which a swap cannot know the shape of, so it is
    left for the breakage note to report rather than silently repointed at a
    path that is just as absent."""
    if token == old_prim:
        return new_prim
    if token == old_prim + '/*':
        return new_prim + '/*'
    return token


def _repoint_patterns(node, old_prim, new_prim) -> None:
    """Move every downstream SoulAssetLib-authored pattern onto a renamed prim. Left
    alone each would match nothing, which this side authors as ZERO prototypes
    rather than an error."""
    if not old_prim or old_prim == new_prim:
        return
    for _owner, parm in _downstream_pattern_parms(node):
        try:
            tokens = parm.evalAsString().split()
            moved = [_renamed_prim(old_prim, new_prim, token) for token in tokens]
            if tokens and moved != tokens:
                parm.set(' '.join(moved))
        except Exception:
            pass


def _parm_drop_target_node(screen_pos):
    """The node whose parameter field *screen_pos* is over: a Parameter pane's
    current node, else the one under a network editor's cursor (falling back to
    its selection, since a parm popup can be open for an unselected node)."""
    try:
        x, y = screen_pos
        tabs = list(hou.ui.floatingPaneTabs()) + list(hou.ui.paneTabs())
        for pane in tabs:
            try:
                if pane.type() != hou.paneTabType.Parm:
                    continue
                if hasattr(pane, 'isCurrentTab') and not pane.isCurrentTab():
                    continue
                box = pane.qtScreenGeometry()
                if (box.x() <= x <= box.x() + box.width()
                        and box.y() <= y <= box.y() + box.height()):
                    return pane.currentNode()
            except Exception:
                continue
    except Exception:
        pass
    pane = _network_editor_at_screen(screen_pos)
    if pane is None:
        return None
    try:
        node = _network_node_at_cursor(pane, pane.cursorPosition(False))
        if node is not None:
            return node
    except Exception:
        pass
    selected = hou.selectedNodes()
    return selected[0] if selected else None


def _rename_swapped_asset(node, display_name) -> None:
    """A swapped compose node takes the new asset's name, and its destination
    prim path with it — a reference re-roots the file AT that path, so the two
    carry the same name and a stale one mislabels the asset everywhere it is
    read. Unique-named rather than skipped on a clash: the swap already
    happened, and a node quietly keeping the old asset's name is the worse
    outcome. A node that does NOT re-root its file is left alone entirely."""
    parm = node.parm('primpath1')
    if parm is None and node.parm('primpath') is None:
        # a sublayer keeps the referenced file's own namespace, so the node name
        # is a label rather than a prim path: renaming it would strand every
        # pattern built from the old name and correct nothing on the stage
        return
    try:
        old_prim = parm.eval() if parm is not None else ''
    except Exception:
        old_prim = ''
    try:
        node.setName(_safe_node_name(display_name), unique_name=True)
    except Exception:
        return
    prim = '/{}'.format(_usd_safe_name(node.name()))
    for parm_name in ('primpath1', 'primpath'):
        target = node.parm(parm_name)
        if target is not None:
            try:
                target.set(prim)
            except Exception:
                pass
    _repoint_patterns(node, old_prim, prim)


def _free_batch_prim_path(node, source_node) -> str:
    """A neutral prim path for a batch node, derived from the node's own name and
    guaranteed absent from the stage it will be authored into.

    Deriving it gives a batch the uniqueness it needs — each drop gets its own
    node counter — but the name is then GENERIC (`copytopoints1`), and a batch
    composes its members into the same stage. In sublayer mode a member keeps its
    own namespace, so a member FILE whose root happens to be that name is
    authored over: the prototypes readback fails and the whole crowd peels into
    per-entry chains, silently. Measured on H22.0.429 with a member rooted
    `/copytopoints1` (card name `Foo`). So suffix until the candidate is free.
    Single-asset chains never take this path; their prims are asset-derived and
    carry no such name."""
    base = '/' + _usd_safe_name(node.name())
    taken = set()
    try:
        taken = {c.GetPath().pathString
                 for c in source_node.stage().GetPseudoRoot().GetChildren()}
    except Exception:
        # an unreadable stage must not abort the caller's parm block, which sits
        # inside one broad try — the plain name is what shipped before the check
        return base
    if base not in taken:
        return base
    n = 1
    while True:
        n += 1
        cand = '{}_{}'.format(base, n)
        if cand not in taken:
            return cand


def _geo_pieces(geo):
    """OBJ import never writes `name` (`o` -> `path`, `g` -> groups). Hierarchical
    values split at the shallowest level that differs: a kit's `Bldg_grp/part`
    names give one piece per building, an Alembic's `/ABC/BldgA/mesh` one per
    building under the shared root, a lone group splits into its parts."""
    for attr in ('name', 'fbx_node_name', 'path'):
        if not geo.findPrimAttrib(attr):
            continue
        vals = sorted(v for v in set(geo.primStringAttribValues(attr)) if v)
        if len(vals) < 2:
            continue
        segs = {v: v.strip('/').split('/') for v in vals}
        depth = len(os.path.commonprefix([s[:-1] for s in segs.values()]))
        tops = {}
        for v, s in segs.items():
            base = ('/' if v.startswith('/') else '') + '/'.join(s[:depth + 1])
            tops.setdefault(base, set()).add(len(s) > depth + 1)
        if len(tops) > 1:
            # `*?[]` glob even inside the quotes; a backslash escapes them.
            pat = lambda base, tail: '@{}="{}{}"'.format(
                attr, re.sub(r'([\\"*?\[\]])', r'\\\1', base), tail)
            return [(base.rsplit('/', 1)[-1] or base, ' '.join(
                        pat(base, tail) for tail, nested in (('', False), ('/*', True))
                        if nested in tops[base]))
                    for base in sorted(tops)]
    groups = [g.name() for g in geo.primGroups()]
    return [(g, g) for g in groups] if len(groups) > 1 else []


_SCATTER_GRID_SPAN = 38.0
_SCATTER_GRID_NPTS = 1000


def _asset_footprint(node, frame=None, prim_path=''):
    """Ground-plane diagonal of *node*'s bounding box, 0.0 if unmeasurable.

    The XZ diagonal, not the full 3D one: height must not inflate the scatter
    grid (a tall thin tree would get a grid as wide as it is tall), but a square
    10x10 footprint has to read as ~14.1 across, not 10, or copies still overlap.

    An animated source is measured at *frame* (a sequence's first frame), not at
    the playbar: sampling wherever the playbar sits makes the scatter grid a
    different size on every drop, and a sequence cooks to nothing at all when the
    current frame is outside its range.
    """
    try:
        if node.type().category() == hou.sopNodeTypeCategory():
            if frame is None:
                node.cook(force=False)
                geo = node.geometry()
            else:
                geo = node.geometryAtFrame(frame)
            size = geo.boundingBox().sizevec()
            return math.hypot(size[0], size[2])
        from pxr import Usd, UsdGeom
        stage = node.stage()
        prim = stage.GetPrimAtPath(prim_path) if prim_path else stage.GetDefaultPrim()
        if not (prim and prim.IsValid()):
            prim = stage.GetPseudoRoot()
        times = [Usd.TimeCode.Default()]
        if frame is not None:
            times.insert(0, Usd.TimeCode(frame))
        elif stage.HasAuthoredTimeCodeRange():
            times.append(Usd.TimeCode(stage.GetStartTimeCode()))
        for time in times:
            # positional (no keywords) + ignoreVisibility, or a pack's invisible Prototypes scope measures nothing
            cache = UsdGeom.BBoxCache(
                time, [UsdGeom.Tokens.default_, UsdGeom.Tokens.render],
                False, bool(prim_path))
            rng = cache.ComputeWorldBound(prim).ComputeAlignedRange()
            if not rng.IsEmpty():
                size = rng.GetSize()
                return math.hypot(size[0], size[2])
        return 0.0
    except Exception:
        return 0.0


def _instance_scatter_grid(node, frame=None, prim_path=''):
    """(grid edge, point count) for the demo scatter, sized to *node*'s footprint.

    Pins the footprint rather than the copy count: a span of N asset-widths with
    a fixed count keeps mean spacing at ~N/sqrt(count) footprints for every
    asset, so a building no longer interpenetrates and a pebble is no longer
    flung apart. Falls back to the pre-0.5.0 fixed 4m/1000 when unmeasurable.
    """
    # ponytail: one global span/count pair; expose as parms if artists retune it
    footprint = _asset_footprint(node, frame, prim_path)
    if footprint <= 0.0:
        return 4.0, 1000
    return footprint * _SCATTER_GRID_SPAN, _SCATTER_GRID_NPTS


def _clip_span(spec) -> int:
    """Frames a member's clip covers, 0 when it carries no time samples."""
    return max(1, int(spec[3]) - int(spec[2]) + 1) if spec else 0


def _is_rigged_fbx_entry(entry: AssetEntry, ext: str) -> bool:
    """True only if *entry* is a detected-rigged .fbx AND the KineFX chain
    make_rigged_fbx_import needs is actually installed — single source of
    truth for every rigged-only decision (forced sopcreate, skipped native
    scatter/piece-splitting), so a node-type-unavailable fallback (plain
    file SOP, no animation) doesn't still get treated as rigged everywhere
    else. *ext* may be dotted or bare, upper or lower case."""
    if ext.lstrip('.').lower() != 'fbx' or not entry.metadata.get('rigged'):
        return False
    from .hou_context import supports_rigged_fbx_chain
    return supports_rigged_fbx_chain()


def _model_slot_attrib(entry: AssetEntry) -> str:
    from .libraries.obj_mtl import gltf_slot_attrib
    if _is_rigged_fbx_entry(entry, os.path.splitext(entry.metadata.get('file', ''))[1]):
        return 'fbx_material_name'
    return gltf_slot_attrib(entry.metadata)


def _instancer_prim_path(inst) -> str:
    """Scene-graph path of the PointInstancer *inst* authored. ``copytopoints``
    names it after the node; ``scatterinstances`` sets its own ``primpath``. Falls
    back to a stage scan, because feeding Retime Instances the wrong path retimes
    nothing at all and says nothing about it."""
    p = inst.parm('primpath')
    guess = (p.eval() if p is not None else '') or '/{}'.format(_usd_safe_name(inst.name()))
    try:
        stage = inst.stage()
        prim = stage.GetPrimAtPath(guess)
        if prim and prim.GetTypeName() == 'PointInstancer':
            return guess
        for other in stage.Traverse():
            if other.GetTypeName() == 'PointInstancer':
                return other.GetPath().pathString
    except Exception:
        pass
    return guess


def _instancer_scatter_wrangle(inst):
    """The scatter attribwrangle driving the instancer *inst*, whichever SOP mode
    built the chain. It used to be reached through input 0, but the instancer now
    takes its points from a SOP network instead of the first input's stage, so the
    wrangle is either the instancer's own SOP child (internal) or a sibling of the
    SOP output the instancer reads (external). None if neither resolves, which the
    crowd caller cannot survive: it builds a per-copy bucket wrangle by hanging
    channel references off this node."""
    own = inst.node('attribwrangle_scatter_attribs')
    if own is not None:
        return own
    # two names for the same thing: `copytopoints` reads its SOP output through
    # `pointsoppath`, `pointinstancer` through `soppath`. Asking only the first
    # left an external-mode Point Instancer crowd with no wrangle, and the crowd
    # caller cannot survive a None (it raises rather than building a wrong retime).
    p = inst.parm('pointsoppath') or inst.parm('soppath')
    if p is None:
        return None
    try:
        out = inst.node(p.eval())
    except Exception:
        return None
    if out is None:
        return None
    # the wrangle sits BESIDE the SOP output, and node() only resolves children on
    # a network — the output SOP itself is not one, so ask its parent
    parent = out.parent()
    return parent.node('attribwrangle_scatter_attribs') if parent is not None else None


def _instancer_prototype_paths(inst) -> list:
    """The ``prototypes`` relationship targets of the instancer *inst* authored,
    from its cooked stage — the only authoritative prototype order (never the
    includepattern string order). [] when unreadable."""
    try:
        stage = inst.stage()
        prim = stage.GetPrimAtPath(_instancer_prim_path(inst))
        rel = prim.GetRelationship('prototypes')
        if rel.IsValid():
            return [t.pathString for t in rel.GetTargets()]
    except Exception:
        pass
    return []


def _sublayer_ns_paths(cached) -> set:
    """Depth-2 prim paths a sublayer compose of *cached* authors — from the
    COMPOSED namespace (a standalone stage open, payloads unloaded), because
    a root-layer-only read misses children composed in via subLayerPaths or
    payloads: a thin root layer has empty ``rootPrims``. Depth-2 listing
    only, never a full prim traverse. A shared FULL path
    (``/materials/Foo`` in two members) merges opinions in the Merge LOP and
    can hand an asset the wrong shader; a shared bare scope (``/materials``
    with different children) is a benign Scope-over-Scope compose and must
    NOT peel. ``''`` live composes and unreadable files report nothing — a
    sopcreate authors only under its own root, and failing open matches the
    solo-drop behaviour."""
    if not cached:
        return set()
    try:
        from pxr import Usd as _Usd
        stage = _Usd.Stage.Open(cached, load=_Usd.Stage.LoadNone)
        out = set()
        for top in stage.GetPseudoRoot().GetAllChildren():
            out.update('/{}/{}'.format(top.GetName(), c.GetName())
                       for c in top.GetAllChildren())
        return out
    except Exception:
        return set()


def is_animated_model_entry(entry: AssetEntry) -> bool:
    """True for a model whose USD bake carries time samples — a rigged/animated
    FBX, an ``$F`` frame sequence, or a lone Alembic with detected motion. VDB
    sequences are excluded: they import through the volume LOP, not the component
    bake, so there is no clip to loop."""
    from .libraries.user import is_vdb
    src = entry.metadata.get('file', '')
    if entry.asset_type != 'model' or not src:
        return False
    if is_vdb(src):
        return False
    if entry.metadata.get('is_sequence'):
        return True
    if os.path.splitext(src)[1].lower() == '.abc':
        return _lone_abc_has_motion(src)
    return _is_rigged_fbx_entry(entry, os.path.splitext(src)[1])


def _attr_pattern_value(pattern: str, attr: str):
    """The quoted value of an ``@attr="value"`` group pattern, or None."""
    m = re.fullmatch(r'@{}="((?:[^"\\]|\\.)*)"'.format(re.escape(attr)), pattern or '')
    return re.sub(r'\\(.)', r'\1', m.group(1)) if m else None


def _globs_any(sop, pattern: str) -> bool:
    """Whether *pattern* (group-field syntax) selects any prim of *sop*'s output."""
    try:
        return bool(sop.geometry().globPrims(pattern))
    except Exception:
        return False


def _globs_prim(sop, pattern: str, prim: int) -> bool:
    # ponytail: Python scan of the glob result; index the numbers if a million-prim slot ever shows up here.
    if prim is None or prim < 0:
        return False
    try:
        return any(p.number() == prim for p in sop.geometry().globPrims(pattern))
    except Exception:
        return False


def _same_node_path(sop, stored: str, current: str) -> bool:
    """Whether a Material-SOP slot path (possibly relative) names *current*."""
    if not stored or not current:
        return False
    if stored == current:
        return True
    try:
        n = sop.node(stored)
        return n is not None and n.path() == current
    except Exception:
        return False


def _detect_matnet_context(pwd, renderer_name: str):
    """Return 'karma' or None for the current network."""
    if pwd is None:
        return None
    node_type = pwd.type().name()
    if node_type == 'subnet':
        try:
            if pwd.childTypeCategory() != hou.vopNodeTypeCategory():
                return None
            kids = pwd.children()
        except Exception:
            return None
        if renderer_name == 'Karma':
            return 'karma'
        if any(c.type().name().startswith('mtlx') for c in kids):
            return 'karma'
    return None


def _is_cop_network(pwd) -> bool:
    """True when *pwd* is a COP network (Copernicus 'Cop', legacy 'Cop2', or '/img' 'CopNet')."""
    if pwd is None:
        return False
    try:
        cat_name = pwd.childTypeCategory().name()
        if cat_name in ('Cop', 'Cop2', 'CopNet'):
            return True
    except Exception:
        pass
    return False


def _is_mat_network(pwd) -> bool:
    """True when *pwd* is a material network container (matnet or materiallibrary)."""
    if pwd is None:
        return False
    try:
        if pwd.path() == '/mat':
            return True
        if pwd.type().name() in ('matnet', 'materiallibrary'):
            return True
    except Exception:
        pass
    return False


def _is_shader_network(pwd) -> bool:
    """True when *pwd* is a shader / VOP network (matnet, materiallibrary, vopnet, or VOP subnet)."""
    if pwd is None:
        return False
    try:
        if pwd.childTypeCategory() == hou.vopNodeTypeCategory():
            return True
        if pwd.type().name() in ('matnet', 'materiallibrary', 'vopnet'):
            return True
    except Exception:
        pass
    return False


def _entry_build_params(entry) -> dict:
    """Base build params for *entry*, plus vendor colour-space facts the builders
    cannot infer — see KNOWN_ISSUES "Fab's fbx PLANT exports store base colour LINEAR"."""
    md = entry.metadata or {}
    params = dict(md.get('params', {}))
    if (md.get('_reader') == 'fab' and md.get('fmt') == 'fbx'
            and getattr(entry, 'asset_type', '') == 'plant'):
        params.setdefault('basecolor_linear', True)
    return params


def _is_template_path(p: str) -> bool:
    """$F/<UDIM> template values never exist on disk as written. The frame
    token uses a negative lookahead so '$FAB_LIBRARY_ROOT'-style env paths
    aren't mistaken for a sequence (mirrors renderers/base.py)."""
    return '<UDIM>' in p or bool(re.search(r'\$F(?![A-Za-z_])', p))


def _is_material_container(node) -> bool:
    """True for a Karma/MaterialX material container (subnet) — the node kinds
    a material import can rebuild in-place."""
    try:
        t = node.type().name()
        if t == 'subnet':
            if node.childTypeCategory() != hou.vopNodeTypeCategory():
                return False
            par = node.parent()
            par_type = par.type().name() if par is not None else ''
            return (par_type == 'materiallibrary'
                    or any(c.type().name().startswith('mtlx')
                           for c in node.children()))
    except Exception:
        pass
    return False


_DROP_PANE = None
_DROP_NET_PWD = None


def _set_drop_pane(pane, pwd=None):
    global _DROP_PANE, _DROP_NET_PWD
    _DROP_PANE = pane
    # Pin the drop network so a load that navigates the pane can't drift a later batch entry's placement into a child's coord space.
    if pwd is not None:
        # viewport drop: pin the viewer's context net with no NE pane
        _DROP_NET_PWD = pwd
        return
    try:
        _DROP_NET_PWD = pane.pwd() if pane is not None else None
    except Exception:
        _DROP_NET_PWD = None


def _network_editor_at_screen(pos):
    """The NetworkEditor pane whose on-screen rect contains global point *pos*
    (an (x, y) tuple), or None. Resolves the drop target deterministically from
    the drop location — paneTabUnderCursor reads the live cursor and is
    unreliable while Qt holds the drag grab, so a drop on the 2nd of two
    network editors otherwise resolves to the 1st.
    """
    if pos is None:
        return None
    x, y = int(pos[0]), int(pos[1])
    try:
        tabs = list(hou.ui.floatingPaneTabs()) + list(hou.ui.paneTabs())
    except Exception:
        return None
    for pt in tabs:
        try:
            if pt.type() != hou.paneTabType.NetworkEditor:
                continue
            if hasattr(pt, 'isCurrentTab') and not pt.isCurrentTab():
                continue
            if pt.qtScreenGeometry().contains(x, y):
                return pt
        except Exception:
            continue
    return None


def _active_network_editor():
    """The network editor a load should target. During a drop this is the pane
    resolved from the drop location (set by set_drop_screen_pos); otherwise the
    desktop's first network editor, matching the long-standing non-drop behavior.
    """
    if _DROP_PANE is not None:
        return _DROP_PANE
    try:
        return hou.ui.curDesktop().paneTabOfType(hou.paneTabType.NetworkEditor)
    except Exception:
        return None


def _network_editor_pwd():
    """Return the current node being viewed in the active network editor pane.

    hou.pwd() in a Python panel reflects the panel's own script context, not
    the network editor's location. This reads the network editor pane directly.
    Falls back to hou.pwd() if no network editor pane is found.

    During a drop the dropped-into network is pinned (``_DROP_NET_PWD``) so a
    multi-asset batch keeps placing into the network the user dropped on, not
    wherever an earlier entry navigated the pane. The pin is validity-probed:
    if that network was destroyed mid-batch (e.g. an in-vopnet rebuild), fall
    back to the live pane rather than returning a dead node.
    """
    if _DROP_NET_PWD is not None:
        try:
            _DROP_NET_PWD.name()
            return _DROP_NET_PWD
        except Exception:
            pass
    try:
        pane = _active_network_editor()
        if pane is not None:
            return pane.pwd()
    except Exception:
        pass
    return hou.pwd()


def _material_library_target():
    """True when the network editor sits inside a materiallibrary — the
    context where load()'s shortcut imports a model/plant drop as its
    material only. The shared-instance grouper must not group there, or it
    bypasses the shortcut and imports geometry under /obj."""
    pwd = _network_editor_pwd()
    try:
        return pwd is not None and pwd.type().name() == 'materiallibrary'
    except Exception:
        return False


def _place_new_nodes(network, before_children, drop_pos=None, anchor=None,
                     layout=False, nodes=None):
    """Position the nodes that became direct children of *network* since
    *before_children* (or the explicit *nodes*), exactly once. ``layout``
    lays out only those nodes first — never the whole network, so hand-placed
    siblings stay put. With *drop_pos* the group shifts so *anchor* (default:
    the lowest new node) lands there; without one, laid-out nodes move right
    of *before_children* so batch loads don't stack. A reused container (no
    new child) and a self-arranged build without a drop position are left
    untouched."""
    if network is None or (drop_pos is None and not layout):
        return
    try:
        new = (list(nodes) if nodes is not None
               else [c for c in network.children() if c not in before_children])
    except Exception:
        return
    if not new:
        return
    if layout:
        try:
            network.layoutChildren(tuple(new))
        except hou.Error:
            return
    try:
        if drop_pos is not None:
            if anchor is None or anchor not in new:
                anchor = min(new, key=lambda n: n.position().y())
            delta = drop_pos - anchor.position()
            for n in new:
                n.setPosition(n.position() + delta)
        elif before_children:
            offset_x = ((max(n.position().x() for n in before_children) + 3.0)
                        - min(n.position().x() for n in new))
            if offset_x > 0.0:
                for n in new:
                    n.setPosition(n.position() + hou.Vector2(offset_x, 0.0))
    except Exception:
        pass


def resolve_lop_material_parent(lop_ctx):
    """Pick the materiallibrary LOP that a newly-built material should land in.

    Resolution rule (first match wins):
      1. If *lop_ctx* itself is a ``materiallibrary``, return it (user navigated
         inside one — clearly wants materials to land there).
      2. Else if the current selection contains exactly one ``materiallibrary``
         whose parent is *lop_ctx*, return that one (user explicitly selected it).
      3. Otherwise create a fresh ``materiallibrary`` as a child of *lop_ctx``
         named ``soul_materiallibrary`` and return it.

    We deliberately do NOT scan siblings — each clean drop into a bare LOP
    network produces a new library unless the user made their intent explicit
    via navigation or selection.
    """
    if lop_ctx is None:
        lop_ctx = hou.node('/stage')
    if lop_ctx is None:
        return None

    # 1) Already inside a materiallibrary.
    try:
        if lop_ctx.type().name() == 'materiallibrary':
            return lop_ctx
    except Exception:
        pass

    # 2) Exactly one materiallibrary selected at this level.
    try:
        selected = [
            n for n in hou.selectedNodes()
            if n.parent() == lop_ctx and n.type().name() == 'materiallibrary'
        ]
        if len(selected) == 1:
            return selected[0]
    except Exception:
        pass

    # 3) Fresh library. Houdini auto-suffixes on collision.
    try:
        return lop_ctx.createNode('materiallibrary', 'materiallibrary')
    except Exception:
        return None


def resolve_material_parent(parent):
    """Where a material should be built when no *parent* was passed: the matnet or
    materiallibrary under the active network editor, else /mat. Shared by the renderer
    builders, which all resolved this identically."""
    if parent is not None:
        return parent
    from .hou_context import is_lop_context, is_materiallibrary
    try:
        pane = _active_network_editor()
        ctx = pane.pwd() if pane else hou.pwd()
    except Exception:
        ctx = hou.pwd()
    if ctx and ctx.type().name() == 'matnet':
        return ctx
    # materiallibrary has Vop childTypeCategory so is_lop_context misses it; the OR catches it.
    if is_lop_context(ctx) or is_materiallibrary(ctx):
        return resolve_lop_material_parent(ctx)
    mat = hou.node('/mat')
    if mat is None:
        mat = hou.node('/').createNode('matnet', 'mat')
    return mat


_GEO_SWAP_NODE_PARMS = {
    'file': 'file',
    'filecache': 'file',
    'filecache::2.0': 'file',
    'usdimport': 'filepath1',
    'alembic': 'fileName',
    'gltf': 'filename',
    'fbxcharacterimport': 'fbxfile',
    'fbxanimimport': 'fbxfile',
    'reference': 'filepath1',
    'reference::2.0': 'filepath1',
    'sublayer': 'filepath1',
    'assetreference': 'filepath',
    'configurelayer': 'savepath',
}


def _find_geo_file_parm(node):
    """Return the geometry/file path parameter on *node* suitable for swap, or None."""
    if node is None:
        return None
    try:
        tname = (node.type().name() or '').lower()
    except Exception:
        return None
    base_tname = tname.split('::', 1)[0]
    parm_name = _GEO_SWAP_NODE_PARMS.get(tname) or _GEO_SWAP_NODE_PARMS.get(base_tname)
    if parm_name:
        try:
            p = node.parm(parm_name)
            if p is not None:
                return p
        except Exception:
            pass
    for cand in ('file', 'filepath1', 'filepath', 'fileName', 'filename'):
        try:
            p = node.parm(cand)
            if p is None:
                continue
            pt = p.parmTemplate()
            if pt is not None and pt.stringType() == hou.stringParmType.FileReference:
                return p
        except Exception:
            continue
    return None


def _to_relative_path(file_path: str, allow_spaces: bool = False) -> str:
    norm_file = os.path.normpath(file_path)
    input_has_space = ' ' in file_path
    for var in _PATH_ENV_VARS:
        root = os.environ.get(var, '')
        if not root:
            with contextlib.suppress(Exception):
                root = hou.getenv(var) or ''
        if root:
            try:
                rel = os.path.relpath(norm_file, os.path.normpath(root))
                if rel != os.pardir and not rel.startswith(os.pardir + os.sep):
                    result = f'${var}' if rel == '.' else '${}/{}'.format(var, rel.replace('\\', '/'))
                    if allow_spaces or ' ' not in result or input_has_space:
                        return result
            except ValueError:
                pass
    return file_path


def cache_root(fallback_dir: str, use_hip: bool) -> str:
    """Effective cache root: $HIP when *use_hip*, else *fallback_dir*
    (the asset's own folder)."""
    if not use_hip:
        return fallback_dir
    try:
        return hou.text.expandString('$HIP') or fallback_dir
    except Exception:
        return fallback_dir


def candidate_cache_roots(src_dir: str, use_hip: bool) -> list:
    """Both possible cache roots in preferred-first order, so cache lookups
    survive a `usd_cache_to_hip` toggle or a File→Save As across sessions."""
    try:
        hip = hou.text.expandString('$HIP') or ''
    except Exception:
        hip = ''
    pref = hip if use_hip else src_dir
    alt  = src_dir if use_hip else hip
    out = [r for r in (pref, alt) if r]
    return list(dict.fromkeys(out))


def model_bake_plan(entry: AssetEntry):
    """(src_abs, lods, gltf_lod) for a model bake — the same LOD rules as
    _load_model_lop: the High/source mesh joins only when picked, and a picked
    LOD collapses the bake to that single file."""
    HIGH_LOD = 99
    src_abs = entry.metadata.get('file', '')
    selected = entry.metadata.get('selected_lod')
    lods = [d for d in entry.metadata.get('lods', []) if 'fbx' in d
            and (d.get('lod', 0) != HIGH_LOD or d.get('lod') == selected)]
    if selected is not None and len(lods) > 1:
        chosen = next((d for d in lods if d.get('lod') == selected), None)
        if chosen is not None:
            src_abs, lods = chosen['fbx'], [chosen]
    ext = os.path.splitext(src_abs)[1].lower()
    gltf_lod = selected if ext in ('.gltf', '.glb') else None
    return src_abs, lods, gltf_lod


def plant_bake_plan(entry: AssetEntry):
    """(vars_data, selected_lod) — the same variant/LOD choice as _load_plant."""
    return entry.metadata.get('vars') or [], entry.metadata.get('selected_lod', 0)


def find_model_usd(entry: AssetEntry, renderer_name: str, cache_roots,
                   renderer_suffix: bool = True, material_type=None) -> str:
    """Existing USD for a model entry — the native file (if present on disk) or a
    fresh cache under the first of *cache_roots* (preferred-first) that has one."""
    from . import usd_baker
    vars_data, sel_lod = plant_bake_plan(entry)
    if vars_data:
        for root in cache_roots:
            cached = usd_baker.find_vars_cache(entry.folder_path, entry.name, sel_lod,
                                               cache_root=root, renderer=renderer_name,
                                               renderer_suffix=renderer_suffix)
            if (cached and usd_baker.is_fresh_vars(vars_data, sel_lod, cached)
                    and usd_baker.is_current_material_builder(cached, renderer_name, material_type)):
                return cached
        return ''
    src_abs, lods, gltf_lod = model_bake_plan(entry)
    if not src_abs:
        return ''
    if os.path.splitext(src_abs)[1].lower() in ('.usd', '.usda', '.usdc', '.usdz'):
        return src_abs if os.path.isfile(src_abs) else ''
    is_seq = bool(entry.metadata.get('is_sequence'))
    ext = os.path.splitext(src_abs)[1]
    is_rig = None
    lone_abc_fr = None
    for root in cache_roots:
        if len(lods) > 1:
            cached = usd_baker.find_lods_cache(lods, cache_root=root, renderer=renderer_name,
                renderer_suffix=renderer_suffix)
            fresh = bool(cached) and usd_baker.is_fresh_lods(lods, cached)
        else:
            cached = usd_baker.find_model_cache(src_abs, cache_root=root, renderer=renderer_name,
                                                selected_lod=gltf_lod, renderer_suffix=renderer_suffix)
            if not cached:
                continue
            if is_rig is None:
                # rigged bakes to UsdSkel — gate on the skel stamp so a legacy frozen cache re-bakes (same gate as the bake path)
                is_rig = _is_rigged_fbx_entry(entry, ext)
            if is_seq:
                fresh = usd_baker.is_fresh_seq(
                    entry.metadata.get('members'), entry.metadata.get('frame_range'), cached)
            elif is_rig:
                fresh = usd_baker.is_fresh_skel(src_abs, cached)
            else:
                if lone_abc_fr is None:
                    lone_abc_fr = _effective_bake_frame_range(entry, src_abs)
                if lone_abc_fr:
                    fresh = usd_baker.is_fresh_abc_anim(src_abs, lone_abc_fr, cached)
                else:
                    fresh = usd_baker.is_fresh(src_abs, cached)
        from .libraries import obj_mtl
        if (fresh and obj_mtl.cache_fresh(entry, cached)
                and usd_baker.is_current_material_builder(cached, renderer_name, material_type)):
            return cached
    return ''


def model_usd_path(entry: AssetEntry, renderer_name: str, cache_roots,
                   renderer_suffix: bool = True, material_type=None) -> str:
    """Where the model's USD lives or will be baked (under the preferred root) —
    stable before and after the bake (Houdini's asset gallery reads it before
    prepareItemForUse)."""
    from . import usd_baker
    existing = find_model_usd(entry, renderer_name, cache_roots, renderer_suffix, material_type)
    if existing:
        return existing
    vars_data, sel_lod = plant_bake_plan(entry)
    if vars_data:
        for root in cache_roots:
            stale = usd_baker.find_vars_cache(entry.folder_path, entry.name, sel_lod,
                                              cache_root=root, renderer=renderer_name,
                                              renderer_suffix=renderer_suffix)
            if (stale and usd_baker.can_write_output(stale, root)
                    and usd_baker.cache_belongs_to_renderer(stale, renderer_name)):
                return stale
        return usd_baker.cache_path_for_vars(entry.folder_path, entry.name, sel_lod,
                                             cache_root=cache_roots[0], renderer=renderer_name,
                                             renderer_suffix=renderer_suffix)
    src_abs, lods, gltf_lod = model_bake_plan(entry)
    if not src_abs:
        return ''
    for root in cache_roots:
        stale = (usd_baker.find_lods_cache(lods, cache_root=root, renderer=renderer_name,
                                          renderer_suffix=renderer_suffix)
                 if len(lods) > 1 else
                 usd_baker.find_model_cache(src_abs, cache_root=root, renderer=renderer_name,
                                            selected_lod=gltf_lod, renderer_suffix=renderer_suffix))
        if (stale and usd_baker.can_write_output(stale, root)
                and usd_baker.cache_belongs_to_renderer(stale, renderer_name)):
            return stale
    preferred = cache_roots[0]
    if len(lods) > 1:
        return usd_baker.cache_path_for_lods(lods, cache_root=preferred, renderer=renderer_name,
            renderer_suffix=renderer_suffix)
    return usd_baker.cache_path_for(src_abs, cache_root=preferred, renderer=renderer_name,
                                    selected_lod=gltf_lod, renderer_suffix=renderer_suffix)


_DEPENDENCY_KEY_PREFIXES = ('geo_', 'dep_')   # Quixel geo_lod*/geo_var*, Cargo dep_N: cache hydration, not maps


def texture_channels(files) -> dict:
    """The PBR channel -> path part of a get_asset_files() map: no 'file', no
    dependency keys, no empty paths — the one test for "has textures".

    A multi-material entry's '<material>:<channel>' keys are NOT channels; they
    belong to mat_channel_sets(). Letting them through made a 23-set KB3D asset
    look textured to every single-material caller, which then built one blank
    material from 117 unrecognised channel names."""
    return {k: v for k, v in (files or {}).items()
            if v and k != 'file' and ':' not in k
            and not k.startswith(_DEPENDENCY_KEY_PREFIXES)}


def mat_channel_sets(entry) -> dict:
    """{material name: {channel: path}} for a multi-material entry, else {}.

    The one reader of metadata['mat_channels'] — resolution already picked."""
    mat_sets = (entry.metadata or {}).get('mat_channels') or {}
    if not mat_sets:
        from .libraries import obj_mtl
        return {name: dict(spec['textures']) for name, spec in obj_mtl.materials(entry)[0].items()}
    selected_res = entry.metadata.get('selected_resolution', '')
    return {mat: {ch: pick_resolution(res_map, selected_res)
                  for ch, res_map in (channel_data or {}).items() if res_map}
            for mat, channel_data in mat_sets.items()}


def material_textures(entry: AssetEntry) -> dict:
    """A material entry's channel → path map, without the 'file' key."""
    lib = entry.library
    if lib is None:
        return {}
    try:
        files = lib.get_asset_files(entry) or {}
    except Exception:
        return {}
    return texture_channels(files)


def material_source_dir(entry: AssetEntry, textures: dict = None) -> str:
    """Cache-root anchor for a material — it has no single source file.

    The entry's own folder, NOT a texture's: multi-resolution sets keep their maps
    in per-res subfolders, so anchoring on a texture would move the cache between
    ``<asset>/1K/usd/`` and ``<asset>/4K/usd/`` when the resolution changes and
    strand every scene already referencing the old path."""
    if entry.folder_path:
        return entry.folder_path
    tex = material_textures(entry) if textures is None else textures
    for _channel, path in sorted(tex.items()):
        if path:
            return os.path.dirname(path)
    return ''


def material_identity(entry: AssetEntry) -> str:
    from . import usd_baker
    return usd_baker.material_identity(getattr(entry.library, 'name', ''), entry.folder_path)


def find_material_usd(entry: AssetEntry, cache_roots, textures, stamp=None, builder='') -> str:
    """Fresh material USD under the first of *cache_roots* that has one, else ''."""
    from . import usd_baker
    ident = material_identity(entry)
    for root in cache_roots:
        cached = usd_baker.material_cache_path(root, entry.name, ident, builder)
        if usd_baker.is_fresh_material(cached, textures, stamp):
            return cached
    return ''


def material_usd_path(entry: AssetEntry, cache_roots, textures, stamp=None, builder='') -> str:
    """Where the material's USD lives or will be baked (under the preferred root) —
    stable before and after the bake, and stable across pref changes so a scene
    that references it never needs rebinding. One file per builder."""
    from . import usd_baker
    existing = find_material_usd(entry, cache_roots, textures, stamp, builder)
    if existing:
        return existing
    if not cache_roots:
        return ''
    ident = material_identity(entry)
    # A cache that merely went STALE keeps its location: it is the path scenes
    # already reference, so a rebake must land on it rather than start a second
    # file under the newly-preferred root and strand the first forever.
    for root in cache_roots:
        stale = usd_baker.material_cache_path(root, entry.name, ident, builder)
        if os.path.isfile(stale):
            return stale
    return usd_baker.material_cache_path(cache_roots[0], entry.name, ident, builder)


def _place_new_obj_node(obj_node, new_node, drop_pos=None):
    """Position a freshly-created /obj node.

    If *drop_pos* is given (a ``hou.Vector2`` in /obj's network
    coordinates), place the node there — honours where the user
    dropped the asset on the network editor.

    Otherwise fall back to "right of the rightmost existing node" so
    double-click loads / drops without a tracked cursor still don't
    overlap previous imports.
    """
    if drop_pos is not None:
        new_node.setPosition(drop_pos)
        return

    siblings = [n for n in obj_node.children() if n != new_node]
    if siblings:
        max_x = max(n.position()[0] for n in siblings)
        new_node.setPosition(hou.Vector2(max_x + 3.0, 0))


def _is_network_box_item(item) -> bool:
    return (hasattr(item, 'nodes')
            and (hasattr(item, 'addItem') or hasattr(item, 'addNode'))
            and hasattr(item, 'parent'))


def _network_hits_at_cursor(pane, net_pos):
    """Raw ``networkItemsInBox`` hits in a ±3px box at the cursor, shared by the
    box and node hit-tests. None (not []) when the query itself failed, so a
    caller can tell "nothing here" from "could not ask"."""
    if pane is None or net_pos is None:
        return None
    try:
        screen = pane.posToScreen(net_pos)
        radius = 3
        pos1 = hou.Vector2(screen[0] - radius, screen[1] - radius)
        pos2 = hou.Vector2(screen[0] + radius, screen[1] + radius)
        return list(pane.networkItemsInBox(pos1, pos2) or ())
    except Exception:
        return None


def _network_node_at_cursor(pane, net_pos):
    """The node under the cursor — the node a drop would land on, or None.

    Only a node is ever readable here: measured over a node at ~500 points in
    both the plain and ``for_drop=True`` forms, ``networkItemsInBox`` returns
    ``node``/``name``/``flagindicator``/``input``/``output``/``multiinput`` and
    never a parameter name, so there is no "which parm field" to be had."""
    hits = _network_hits_at_cursor(pane, net_pos)
    if hits is None:
        return None
    for hit in hits:
        try:
            item = hit[0]
        except Exception:
            continue
        if isinstance(item, hou.Node):
            return item
    return None


def _network_box_at_cursor(pane, net_pos):
    if pane is None or net_pos is None:
        return None
    hits = _network_hits_at_cursor(pane, net_pos)
    if hits is None:
        return None
    boxes = []
    for hit in hits:
        try:
            item = hit[0]
        except Exception:
            continue
        if _is_network_box_item(item) and not (getattr(item, 'isMinimized', None) and item.isMinimized()):
            boxes.append(item)
    if not boxes:
        try:
            boxes = [
                box for box in pane.pwd().networkBoxes()
                if _network_box_contains_pos(box, net_pos)
            ]
        except Exception:
            return None
        if not boxes:
            return None
    try:
        return min(boxes, key=lambda box: box.size()[0] * box.size()[1])
    except Exception:
        return boxes[0]


def _network_box_contains_pos(box, pos) -> bool:
    try:
        if getattr(box, 'isMinimized', None) and box.isMinimized():
            return False
        bpos = box.position()
        bsize = box.size()
        x0 = bpos[0]
        x1 = bpos[0] + bsize[0]
        y0 = bpos[1]
        y1 = bpos[1] + bsize[1]
        x = pos[0]
        y = pos[1]
        return min(x0, x1) <= x <= max(x0, x1) and min(y0, y1) <= y <= max(y0, y1)
    except Exception:
        return False


_PBR_CHANNEL_SYNONYMS = {
    'basecolor': [
        'basecolor', 'base_color', 'basecolo', 'basecol', 'base_col', 'color', 'col',
        'diffuse', 'diff', 'albedo', 'diffuse_color', 'base_color_texture',
        'diffuse_map', 'diff_map', 'basecolor_map', 'base_color_map',
        'albedo_map', 'col_map', 'color_map', 'diffuse_file', 'diff_file',
        'diffusetexture', 'basecolortexture', 'albedotexture', 'texture', 'map',
    ],
    'roughness': [
        'roughness', 'rough', 'specular_roughness', 'spec_rough',
        'rough_map', 'roughness_map', 'roughness_texture', 'rough_tex',
        'spec_roughness', 'specrough', 'specular_rough', 'roughtexture',
        'roughness_file', 'rough_file',
    ],
    'normal': [
        'normal', 'norm', 'nor', 'nrm', 'normalmap', 'normal_map',
        'normalgl', 'normal_gl', 'normaldx', 'normal_dx',
        'tangent_normal', 'normals', 'norm_map', 'nor_map', 'normal_tex',
        'bump_normal', 'n_map', 'normal_filepath', 'normalfilepath',
        'normal_file', 'norm_file',
    ],
    'metallic': [
        'metallic', 'metalness', 'metal', 'metal_map', 'metallic_map',
        'metalness_map', 'metal_texture', 'metallic_texture', 'metalness_texture', 'met',
        'metallic_file', 'metal_file', 'metalness_file',
    ],
    'displacement': [
        'displacement', 'disp', 'disp_map', 'displacement_map',
        'displacement_texture', 'disp_tex', 'height', 'height_map',
        'height_texture', 'height_file', 'heightfile', 'displacement_file', 'disp_file',
    ],
    'ambient_occlusion': [
        'ambient_occlusion', 'ambientocclusion', 'occlusion', 'ao',
        'ao_map', 'ao_texture', 'occ', 'occ_map', 'ao_file', 'occlusion_file',
    ],
    'emission': [
        'emission', 'emissive', 'emit', 'emission_color', 'emission_map',
        'emissive_map', 'emission_texture', 'emissive_texture',
        'emission_file', 'emissive_file',
    ],
    'opacity': [
        'opacity', 'alpha', 'cutout', 'transparency', 'opacity_map',
        'alpha_map', 'cutout_map', 'mask', 'opacity_file', 'alpha_file',
    ],
    'arm': [
        'arm', 'orm', 'rma', 'arm_map', 'orm_map', 'rma_map',
        'packed_map', 'packed_texture', 'arm_texture', 'orm_texture',
        'mr', 'mr_map', 'mr_texture', 'mr_packed',
    ],
    'puzzlematte': [
        'puzzlematte', 'puzzle_matte', 'puzzlematte_map', 'puzzlematte_texture',
        'puzzlematte_file',
    ],
    'specular': [
        'specular', 'spec', 'spec_map', 'specular_map', 'spec_texture',
        'specular_file', 'spec_file',
    ],
}


def _clean_str(s: str) -> str:
    return re.sub(r'[^a-z0-9]', '', str(s).lower())


def _match_parm_to_pbr_channel(pname: str, plabel: str = '') -> Optional[Tuple[str, int]]:
    pname = pname.lower()
    plabel = plabel.lower()
    c_pname = _clean_str(pname)
    c_plabel = _clean_str(plabel)

    # 1. Exact match against synonyms
    for ch, syns in _PBR_CHANNEL_SYNONYMS.items():
        for s in syns:
            if pname == s or c_pname == _clean_str(s):
                score = 100 if any(k in s for k in ('map', 'tex', 'file', 'color', 'rough', 'norm')) else 90
                return ch, score

    # 2. Strip prefix / suffix
    stripped = re.sub(r'^(tex_|map_|mat_|pbr_|in_|input_|shader_|parm_)', '', pname)
    stripped = re.sub(r'(_map|_texture|_tex|_file|_filepath|_path|_image|_img)$', '', stripped)
    c_stripped = _clean_str(stripped)
    for ch, syns in _PBR_CHANNEL_SYNONYMS.items():
        for s in syns:
            if stripped == s or c_stripped == _clean_str(s):
                return ch, 80

    # 3. Label matching
    if plabel:
        for ch, syns in _PBR_CHANNEL_SYNONYMS.items():
            for s in syns:
                if s == plabel or _clean_str(s) == c_plabel:
                    return ch, 65
                if len(s) >= 4 and s in plabel:
                    return ch, 50

    return None


def _canonical_pbr_channel(ch: str) -> str:
    m = _match_parm_to_pbr_channel(ch)
    if m:
        return m[0]
    return ch.lower().strip()


def _configure_cop_file_node(node, channel: str = '', file_path: str = '',
                             default_aov: str = 'C') -> None:
    """Configure a Copernicus ``file`` COP node's AOV layer and type (Mono vs RGB).

    - Probes the image via ``addaovs`` so grayscale files that only carry a ``Y``
      layer (no ``C`` layer) keep their real ``Y`` layer instead of warning on a
      missing ``C`` layer. Falls back to *default_aov* (``'C'``) when the file
      cannot be probed (e.g. missing/stub/tokenized paths).
    - B&W / grayscale / scalar data maps (roughness, metalness, ao, height,
      displacement, bump, opacity, gloss, specular, cavity, thickness, etc.)
      are configured as **Mono** (``type1='float'``, ``raw1=1``).
    - Color / normal / packed-RGB maps (basecolor/albedo/diffuse, normal,
      emissive, arm/orm, translucency/sss, etc.) are configured as **RGB**
      (``type1='vector'``), with ``raw1=1`` for linear/data maps and ``raw1=0``
      for sRGB color maps.
    """
    if node is None:
        return
    aovs_parm = node.parm('aovs')
    if aovs_parm is None:
        return

    if not file_path:
        fn_parm = node.parm('filename') or node.parm('file')
        if fn_parm is not None:
            with contextlib.suppress(Exception):
                file_path = fn_parm.evalAsString()

    mono = is_mono_channel(channel, file_path)
    effective_ch = (channel or '').strip().lower() or detect_channel_from_path(file_path)
    is_raw = mono or is_normal_channel(channel, file_path) or _is_data_channel(effective_ch, file_path)

    with contextlib.suppress(Exception):
        # Probe the file's real AOV layers (e.g. 'Y' on mono EXRs vs 'C' on PNG/RGB)
        addaovs = node.parm('addaovs')
        if addaovs is not None:
            aovs_parm.set(0)
            with contextlib.suppress(Exception):
                addaovs.pressButton()

        count = int(aovs_parm.eval())
        if count <= 0:
            aovs_parm.set(1)
            count = 1

        if count >= 1:
            enabled = node.parm('enabled1')
            if enabled is not None:
                enabled.set(1)
            aov1 = node.parm('aov1')
            if aov1 is not None and not aov1.evalAsString():
                aov1.set(default_aov)
            type1 = node.parm('type1')
            if type1 is not None:
                # Copernicus file COP menu: 'float' = Mono, 'vector' = RGB
                type1.set('float' if mono else 'vector')
            raw1 = node.parm('raw1')
            if raw1 is not None:
                raw1.set(1 if is_raw else 0)


def _ensure_cop_default_aov(node, aov_name: str = 'C', channel: str = '',
                            file_path: str = '') -> None:
    """Ensure a Copernicus ``file`` COP node exposes a properly typed AOV output."""
    _configure_cop_file_node(node, channel=channel, file_path=file_path, default_aov=aov_name)


_OCL_RAW_KERNEL_RE = re.compile(
    r'\b(?:__)?kernel\s+void\s+([A-Za-z_][A-Za-z0-9_]*)\s*\('
)
_OCL_BIND_LINE_RE = re.compile(r'^\s*#bind\b', re.MULTILINE)
_OCL_RUNOVER_LINE_RE = re.compile(r'^\s*#runover\s+(\S+)', re.MULTILINE)
_OCL_VAL_BRACE_RE = re.compile(r'val=\{([^}]*)\}')


def _read_opencl_source(cl_path: str) -> str:
    """Read an OpenCL ``.cl`` source file with UTF-8/BOM and Latin-1 fallback."""
    if not cl_path:
        return ''
    for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
        try:
            with open(cl_path, 'r', encoding=enc) as fh:
                return fh.read()
        except UnicodeDecodeError:
            continue
        except OSError:
            return ''
    return ''


def _extract_raw_kernel_name(code: str) -> str:
    """Return kernel function name when *code* uses raw ``kernel void name(...)`` without ``@KERNEL``."""
    if not code or '@KERNEL' in code:
        return ''
    m = _OCL_RAW_KERNEL_RE.search(code)
    return m.group(1) if m else ''


def _parse_ocl_val_tokens(raw_val: str, count: int) -> tuple:
    parts = [p.strip() for p in raw_val.replace(',', ' ').split() if p.strip()]
    nums = []
    for p in parts:
        try:
            nums.append(float(p))
        except ValueError:
            nums.append(0.0)
    if not nums:
        nums = [0.0]
    if len(nums) == 1 and count > 1:
        nums = [nums[0]] * count
    while len(nums) < count:
        nums.append(0.0)
    return tuple(nums[:count])


def _parse_opencl_directives(code: str) -> Tuple[str, list]:
    """Pure-Python fallback parser for ``#runover`` and ``#bind`` directives in OpenCL code."""
    runover = ''
    m_ro = _OCL_RUNOVER_LINE_RE.search(code or '')
    if m_ro:
        runover = m_ro.group(1).strip().lower()

    bindings = []
    for raw_line in (code or '').splitlines():
        line = raw_line.strip()
        if not line.startswith('#bind'):
            continue
        # Strip inline // comments while preserving val={...}
        cmt_idx = line.find('//')
        if cmt_idx >= 0:
            line = line[:cmt_idx].strip()
        # Normalize braced vector val={a, b, c} into a single token before splitting
        braced_vals = []

        def _stash_val(match):
            braced_vals.append(match.group(1))
            return f'val=__BRACED_{len(braced_vals) - 1}__'

        norm = _OCL_VAL_BRACE_RE.sub(_stash_val, line)
        tokens = norm.split()
        if len(tokens) < 3:
            continue

        raw_kind = tokens[1].lower()
        raw_name = tokens[2]
        flags = tokens[3:]

        writeable = ('&' in raw_name)
        optional = ('?' in raw_name)
        readable = ('!' not in raw_name)
        name = raw_name.strip('&?!')
        if not name:
            continue

        btype = 'float'
        layertype = 'floatn'
        layerborder = 'input'
        ramptype = 'vector'
        attribclass = 'point'
        attribtype = 'float'
        attribsize = 1
        vdbtype = 'any'
        portname = ''
        attr_or_vol_name = name
        defval = True
        uipromote = (raw_kind != 'layer')
        intval = 0
        fval = 0.0
        v2val = (0.0, 0.0)
        v3val = (0.0, 0.0, 0.0)
        v4val = (0.0, 0.0, 0.0, 0.0)
        raw_val_str = None

        if raw_kind == 'layer':
            btype = 'layer'
        elif raw_kind == 'parm':
            btype = 'float'
        elif raw_kind == 'ramp':
            btype = 'ramp'
        elif raw_kind == 'volume':
            btype = 'volume'
        elif raw_kind == 'vdb':
            btype = 'vdb'
        elif raw_kind == 'context':
            btype = 'context'
        elif raw_kind in ('point', 'prim', 'primitive', 'detail', 'global', 'vertex', 'attrib'):
            btype = 'attribute'
            attribclass = 'detail' if raw_kind == 'global' else ('prim' if raw_kind == 'primitive' else raw_kind)
        elif raw_kind == 'geo':
            btype = 'geo'
        else:
            btype = raw_kind

        for tok in flags:
            tl = tok.lower()
            if tl == 'read':
                readable = True
            elif tl == 'noread':
                readable = False
            elif tl == 'write':
                writeable = True
            elif tl == 'nowrite':
                writeable = False
            elif tl in ('opt', 'optional'):
                optional = True
            elif tl in ('noopt', 'nooptional'):
                optional = False
            elif tl == 'def':
                defval = True
            elif tl == 'nodef':
                defval = False
            elif tl == 'uipromote':
                uipromote = True
            elif tl == 'nouipromote':
                uipromote = False
            elif tl.startswith('port='):
                portname = tok.split('=', 1)[1]
            elif tl.startswith('portname='):
                portname = tok.split('=', 1)[1]
            elif tl.startswith('name='):
                attr_or_vol_name = tok.split('=', 1)[1]
            elif tl.startswith('border='):
                layerborder = tok.split('=', 1)[1].lower()
            elif tl.startswith('val='):
                raw_val_str = tok.split('=', 1)[1]
                if raw_val_str.startswith('__BRACED_') and raw_val_str.endswith('__'):
                    idx = int(raw_val_str[len('__BRACED_'):-2])
                    raw_val_str = braced_vals[idx]
            elif tl in ('int', 'exint', 'int?', 'int[]'):
                if btype == 'float':
                    btype = 'int'
                elif btype == 'layer':
                    layertype = 'int'
                elif btype == 'vdb':
                    vdbtype = 'int'
                elif btype == 'attribute':
                    attribtype = 'intarray' if tl.endswith('[]') else 'int'
                    attribsize = 0 if tl.endswith('?') else 1
            elif tl in ('float', 'fpreal', 'half', 'double', 'float?', 'float[]'):
                if btype == 'ramp':
                    ramptype = 'float'
                elif btype == 'layer':
                    layertype = 'floatn' if tl == 'float?' else 'float'
                elif btype == 'vdb':
                    vdbtype = 'floatn' if tl == 'float?' else 'float'
                elif btype == 'attribute':
                    attribtype = 'floatarray' if tl.endswith('[]') else 'float'
                    attribsize = 0 if tl == 'float?' else 1
                elif btype == 'float':
                    btype = 'float'
            elif tl in ('float2', 'fpreal2', 'int2'):
                if btype == 'layer':
                    layertype = 'float2'
                elif btype == 'attribute':
                    attribtype = 'int' if tl.startswith('int') else 'float'
                    attribsize = 2
                else:
                    btype = 'float2'
            elif tl in ('float3', 'fpreal3', 'int3'):
                if btype == 'ramp':
                    ramptype = 'vector'
                elif btype == 'layer':
                    layertype = 'float3'
                elif btype == 'vdb':
                    vdbtype = 'vector'
                elif btype == 'attribute':
                    attribtype = 'int' if tl.startswith('int') else 'float'
                    attribsize = 3
                else:
                    btype = 'float3'
            elif tl in ('float4', 'fpreal4', 'int4'):
                if btype == 'layer':
                    layertype = 'float4'
                elif btype == 'attribute':
                    attribtype = 'int' if tl.startswith('int') else 'float'
                    attribsize = 4
                else:
                    btype = 'float4'

        if raw_val_str is not None:
            if btype == 'int':
                try:
                    intval = int(float(raw_val_str))
                except ValueError:
                    intval = 0
            elif btype == 'float':
                try:
                    fval = float(raw_val_str)
                except ValueError:
                    fval = 0.0
            elif btype == 'float2':
                v2val = _parse_ocl_val_tokens(raw_val_str, 2)
            elif btype == 'float3':
                v3val = _parse_ocl_val_tokens(raw_val_str, 3)
            elif btype == 'float4':
                v4val = _parse_ocl_val_tokens(raw_val_str, 4)

        bindings.append({
            'name': name,
            'type': btype,
            'layertype': layertype,
            'layerborder': layerborder,
            'ramptype': ramptype,
            'attribclass': attribclass,
            'attribtype': attribtype,
            'attribsize': attribsize,
            'vdbtype': vdbtype,
            'portname': portname,
            'attribute': attr_or_vol_name,
            'volume': attr_or_vol_name,
            'readable': readable,
            'writeable': writeable,
            'optional': optional,
            'defval': defval,
            'uipromote': uipromote,
            'intval': intval,
            'fval': fval,
            'v2val': v2val,
            'v3val': v3val,
            'v4val': v4val,
        })

    return runover, bindings


def _configure_cop_opencl_fallback(node, code: str) -> None:
    """Fallback OpenCL COP configuration when ``vexpressionmenu`` is unavailable."""
    import hou

    runover, bindings = _parse_opencl_directives(code)
    if runover:
        ro_parm = node.parm('options_runover') or node.parm('runover')
        if ro_parm is not None:
            with contextlib.suppress(Exception):
                ro_parm.set(runover)

    inputs_parm = node.parm('inputs')
    outputs_parm = node.parm('outputs')
    bind_parm = node.parm('bindings')

    spare_specs = []
    channellinks = []
    has_output_layer = False

    def _set_parm(pname: str, value) -> None:
        p = node.parm(pname) or node.parmTuple(pname)
        if p is not None:
            with contextlib.suppress(Exception):
                p.set(value)

    for b in bindings:
        btype = b['type']
        is_layer = (btype == 'layer')
        is_geo = btype in ('attribute', 'volume', 'vdb', 'geo')
        is_parm_type = btype in ('int', 'float', 'float2', 'float3', 'float4', 'ramp')
        needs_parm = (is_parm_type and b['uipromote']) or (
            (is_layer or is_geo) and b['readable'] and b['optional'] and b['defval'] and b['uipromote']
        )

        if needs_parm and bind_parm is not None:
            idx = int(bind_parm.eval()) + 1
            bind_parm.set(idx)
            prefix = f'bindings{idx}'
            _set_parm(f'{prefix}_name', b['name'])
            _set_parm(f'{prefix}_type', btype)
            _set_parm(f'{prefix}_readable', b['readable'])
            _set_parm(f'{prefix}_writeable', b['writeable'])
            _set_parm(f'{prefix}_optional', b['optional'])
            _set_parm(f'{prefix}_defval', b['defval'])
            if is_layer:
                _set_parm(f'{prefix}_layertype', b['layertype'])
                _set_parm(f'{prefix}_layerborder', b['layerborder'])
            elif btype == 'ramp':
                _set_parm(f'{prefix}_ramptype', b['ramptype'])

            internal = b['name']
            if node.parm(internal) is not None or node.parmTuple(internal) is not None:
                internal = f"{b['name']}_val"
            label = b['name'].replace('_', ' ').title()
            if btype == 'int':
                spare_specs.append(('int', internal, label, 1, (b['intval'],)))
                channellinks.append((internal, f'{prefix}_intval', b['intval']))
            elif btype == 'float':
                spare_specs.append(('float', internal, label, 1, (b['fval'],)))
                channellinks.append((internal, f'{prefix}_fval', b['fval']))
            elif btype == 'float2':
                spare_specs.append(('float', internal, label, 2, b['v2val']))
                channellinks.append((internal, f'{prefix}_v2val', b['v2val']))
            elif btype == 'float3':
                spare_specs.append(('float', internal, label, 3, b['v3val']))
                channellinks.append((internal, f'{prefix}_v3val', b['v3val']))
            elif btype == 'float4':
                spare_specs.append(('float', internal, label, 4, b['v4val']))
                channellinks.append((internal, f'{prefix}_v4val', b['v4val']))
            elif btype == 'ramp':
                spare_specs.append(('ramp', internal, label, b['ramptype'], None))

        if inputs_parm is not None and (b['readable'] or (not b['readable'] and not b['writeable'])) and (is_layer or is_geo):
            port = b['portname'] or b['name']
            cur_in = int(inputs_parm.eval())
            existing = {
                (node.parm(f'input{i}_name').evalAsString() if node.parm(f'input{i}_name') is not None else '')
                for i in range(1, cur_in + 1)
            }
            if port not in existing:
                idx = cur_in + 1
                inputs_parm.set(idx)
                _set_parm(f'input{idx}_name', port)
                in_type = 'geo' if is_geo else ('metadata' if (not b['readable'] and not b['writeable']) else b['layertype'])
                _set_parm(f'input{idx}_type', in_type)
                _set_parm(f'input{idx}_optional', b['optional'])

        if outputs_parm is not None and b['writeable'] and (is_layer or is_geo):
            port = b['portname'] or b['name']
            has_output_layer = has_output_layer or is_layer
            cur_out = int(outputs_parm.eval())
            existing = {
                (node.parm(f'output{i}_name').evalAsString() if node.parm(f'output{i}_name') is not None else '')
                for i in range(1, cur_out + 1)
            }
            if port not in existing:
                idx = cur_out + 1
                outputs_parm.set(idx)
                _set_parm(f'output{idx}_name', port)
                _set_parm(f'output{idx}_type', 'geo' if is_geo else b['layertype'])

    if inputs_parm is not None and outputs_parm is not None:
        if int(inputs_parm.eval()) == 0 and int(outputs_parm.eval()) > 0 and has_output_layer:
            inputs_parm.set(1)
            _set_parm('input1_name', '')
            _set_parm('input1_optional', True)

    if spare_specs and hasattr(node, 'parmTemplateGroup') and hasattr(node, 'setParmTemplateGroup'):
        with contextlib.suppress(Exception):
            ptg = node.parmTemplateGroup()
            for kind, name, label, size_or_type, defval in spare_specs:
                if ptg.find(name) is not None:
                    continue
                if kind == 'int' and hasattr(hou, 'IntParmTemplate'):
                    ptg.append(hou.IntParmTemplate(name, label, size_or_type, default_value=defval))
                elif kind == 'float' and hasattr(hou, 'FloatParmTemplate'):
                    ptg.append(hou.FloatParmTemplate(name, label, size_or_type, default_value=defval))
                elif kind == 'ramp' and hasattr(hou, 'RampParmTemplate'):
                    rtype = getattr(getattr(hou, 'rampParmType', None), 'Float' if size_or_type == 'float' else 'Color', None)
                    if rtype is not None:
                        ptg.append(hou.RampParmTemplate(name, label, rtype))
            node.setParmTemplateGroup(ptg)

    for internal, srcname, val in channellinks:
        sp = node.parm(internal) or node.parmTuple(internal)
        src = node.parm(srcname) or node.parmTuple(srcname)
        if sp is not None:
            with contextlib.suppress(Exception):
                sp.set(val)
        if src is not None and sp is not None:
            with contextlib.suppress(Exception):
                src.set(sp)


def configure_cop_opencl_node(node, cl_path: str = '', code: Optional[str] = None) -> bool:
    """Populate a Copernicus ``opencl`` COP node from a ``.cl`` file and configure
    its Run Over mode, Signature inputs/outputs, Bindings, and spare parameters."""
    if node is None:
        return False

    src = _read_opencl_source(cl_path) if code is None else code
    if not src:
        return False

    kernel_parm = node.parm('kernelcode')
    if kernel_parm is not None:
        kernel_parm.set(src)

    raw_kernel = _extract_raw_kernel_name(src)
    if raw_kernel:
        kname_parm = node.parm('kernelname')
        if kname_parm is not None:
            with contextlib.suppress(Exception):
                kname_parm.set(raw_kernel)

    has_bindings = False
    try:
        import hou
        ocl_extract = getattr(getattr(hou, 'text', None), 'oclExtractBindings', None)
        if callable(ocl_extract):
            has_bindings = bool(ocl_extract(src))
        else:
            has_bindings = bool(_OCL_BIND_LINE_RE.search(src))
    except Exception:
        has_bindings = bool(_OCL_BIND_LINE_RE.search(src))

    if has_bindings:
        # Reset default/stale ports and bindings so the file's directives own the signature.
        for mp_name in ('inputs', 'outputs', 'bindings'):
            mp = node.parm(mp_name)
            if mp is not None:
                with contextlib.suppress(Exception):
                    mp.set(0)

    try:
        import vexpressionmenu
        builder = getattr(vexpressionmenu, 'createSpareParmsFromOCLBindings', None)
        if callable(builder):
            builder(node, 'kernelcode')
            return True
    except (ImportError, AttributeError):
        pass

    _configure_cop_opencl_fallback(node, src)
    return True


def _attach_mtlx_normalmap(parent, tex_node):
    """Create and wire a Karma MikkT-configured ``mtlxnormalmap`` downstream of *tex_node*."""
    if parent is None or tex_node is None:
        return None
    nm_name = _safe_node_name(f'{tex_node.name()}_normalmap')
    normalmap = parent.createNode('mtlxnormalmap', nm_name)
    configure_mtlx_normalmap_mikkt(normalmap)
    with contextlib.suppress(Exception):
        normalmap.setInput(0, tex_node, 0)
    with contextlib.suppress(Exception):
        normalmap.setName(nm_name, unique_name=True)
    with contextlib.suppress(Exception):
        pos = tex_node.position()
        normalmap.setPosition(hou.Vector2(float(pos[0]) + 3.0, float(pos[1])))
    return normalmap


class AssetLoader:
    """Orchestrates loading assets from a library into the Houdini scene."""

    def __init__(self):
        self._builders: Dict[str, MaterialBuilder] = {}
        self._import_settings: dict = {}
        self._matnet_placement: str = 'current'  # 'current' | 'global' | 'obj' | 'sop'
        self._import_into_active_geo: bool = True
        self._extra_roots: list = []  # list of (raw_prefix, expanded_prefix)
        self._bump_mode: str = 'normal_substitute'  # 'normal_substitute' | 'displacement'
        self._material_type: str = 'openpbr'      # 'standard' | 'openpbr'
        self._prefer_mtlx_builder: bool = False
        self._use_absolute_paths: bool = False
        self._uv_mode: str = 'uv'                  # 'uv' | 'triplanar'
        self._material_assign_attr: str = 'shop_materialpath'
        self._ask_scatter_pieces: bool = False
        self.import_notes: list = []   # what the current batch could not do, for the footer
        self._default_instance_method: str = DEFAULT_INSTANCE_METHOD
        self._instancing_sop_mode: str = DEFAULT_SOP_MODE
        self._mat_path_relative: bool = True
        self._simple_import: bool = False
        self._sop_geo_import_mode: str = 'ask'   # 'ask' | 'simple' | 'full'
        self._batch_sop_import_mode: Optional[str] = None
        self._split_pieces: str = 'sop'          # 'off' | 'sop' | 'obj'
        # USD/LOPs model import mode: 'auto' | 'bake' | 'sopcreate'
        self._usd_import_mode: str = 'auto'
        # How baked/native USD files compose into the stage: 'reference' | 'sublayer'
        self._usd_compose_mode: str = 'reference'
        # When True, a merged crowd authors ONE multi-entry `reference`/`sublayer`
        # LOP (num_files = N) instead of one file node per member plus a merge.
        self._combine_crowd_references: bool = True
        # Proxy polyreduce percentage for Component Builder bake.
        self._proxy_reduce_pct: int = 20
        # When True and a fresh baked .usd cache exists, reference it directly
        # instead of rebuilding the Component Builder chain.
        self._prefer_cached_usd: bool = True
        # When True, USD caches go to `$HIP/usd/<stem>/...` instead of next
        # to the source asset. Useful when the user knows they'll be
        # collecting caches later (e.g. for shot delivery).
        self._usd_cache_to_hip: bool = False
        self._usd_renderer_suffix: bool = True
        # 'use' | 'rebake' | None — first time a load finds a cache only at
        # the alternate (non-preferred) root, prompt; remember the answer
        # for the rest of the session. None means "ask".
        self._alt_cache_choice = None
        # When True, destroy the Component Builder nodes after a successful
        # bake and leave only the reference/sublayer pointing to the .usd.
        self._cleanup_after_bake: bool = True
        # Cached materiallibrary LOP shared across a single batch load so that
        # multi-selecting materials and dropping them together lands them all
        # inside one library. Populated lazily on the first LOP-context
        # material in a batch; cleared by end_batch().
        self._lop_material_parent = None
        # Pre-batch matlib children, consumed by _reveal_batch_materials.
        self._batch_matlib_before = None
        self._in_batch: bool = False
        # A material build that hit a missing renderer this batch; geometry still
        # loads (renderer-independent), the material is skipped, and the panel
        # shows one message after the batch.
        self._renderer_unavailable = None
        # Cached palette export mode for batch loads — set on first prompted
        # entry, reused for the rest so the dialog fires only once per batch.
        self._palette_export_mode = None
        # Optional global screen position from the most recent NE drop. When
        # set, new nodes are placed under the cursor instead of at the centre
        # of the visible network area.
        self._drop_screen_pos: tuple = None
        self._drop_whole_object = False
        self._drop_component_default = True
        self._drop_obj_component = None
        self._drop_net_pos = None
        self._drop_network_box = None
        self._drop_box_parent = None
        self._drop_box_before = None
        # The compose node this drop swaps the file into, armed per drop.
        self._swap_target = None
        self._drop_index: int = 0
        # This entry's drop position, set once per asset by _advance_entry_drop_pos.
        self._cur_drop_pos = None
        self._drop_world_pos = None
        self._drop_is_viewport = False
        self._drop_viewer = None
        self._world_drop_index: int = 0
        self._replace_selected = False
        self._sel_replace_queue = None
        self._stayed_remote = []
        # Pre-warm Houdini's node-type-category singletons so the first asset
        # drop of the session doesn't pay the ~90ms lazy-init cost for
        # `hou.lopNodeTypeCategory()` (measured: Karma first drop 262→110ms,
        # Redshift first drop dropped similarly). The calls are cheap once
        # warm — doing it here shifts the cost to panel startup (already a
        # "loading" moment) where it blends in.
        try:
            hou.lopNodeTypeCategory()
            hou.sopNodeTypeCategory()
            hou.objNodeTypeCategory()
        except Exception:
            pass

    def _reset_drop_state(self, screen_pos=None, whole_object=False,
                          component_default=True, net_pos=None):
        self._drop_light_target = None
        self._drop_screen_pos = screen_pos
        self._drop_whole_object = whole_object
        self._drop_component_default = component_default
        self._drop_obj_component = None
        self._drop_net_pos = net_pos
        self._cur_drop_pos = None
        self._drop_network_box = None
        self._drop_box_parent = None
        self._drop_box_before = None
        self._swap_target = None
        self._drop_world_pos = None
        self._drop_is_viewport = False
        self._drop_viewer = None
        self._world_drop_index = 0

    def set_drop_screen_pos(self, pos, whole_object=False, component_default=True):
        """Snapshot the network-space cursor position for node placement.

        Called once at the start of a drop before any node creation.
        Capturing early avoids stale reads — ``pane.cursorPosition()``
        can drift once ``createNode()`` triggers internal event processing.
        *whole_object* skips per-component targeting for this drop;
        *component_default* is the preference Ctrl inverted (status hint only).
        """
        self._reset_drop_state(screen_pos=pos, whole_object=whole_object,
                               component_default=component_default)
        try:
            pane = _network_editor_at_screen(pos)
        except Exception:
            pane = None
        if pane is None and pos is not None:
            from . import viewport_drop
            sv = viewport_drop.scene_viewer_at_screen(pos)
            if sv is not None:
                net, is_lop = viewport_drop.viewer_target_network(sv)
                _set_drop_pane(None, pwd=net)
                self._drop_is_viewport = True
                self._drop_viewer = sv
                self._drop_world_pos = viewport_drop.world_pos_from_drop(sv, pos)
                return
        _set_drop_pane(pane)
        if pane is not None:
            try:
                self._drop_net_pos = pane.cursorPosition()
                self._drop_light_target = _network_node_at_cursor(pane, self._drop_net_pos)
                self._drop_network_box = _network_box_at_cursor(
                    pane, self._drop_net_pos)
            except Exception:
                pass

    def set_drop_net_pos(self, pane, pos):
        """Pin an explicit network-space placement position and target pane."""
        self._reset_drop_state(net_pos=pos)
        _set_drop_pane(pane)
        if pane is not None and pos is not None:
            try:
                self._drop_light_target = _network_node_at_cursor(pane, pos)
                self._drop_network_box = _network_box_at_cursor(pane, pos)
            except Exception:
                pass

    def arm_usd_swap(self, entries):
        """Arm the swap gesture: a USD dropped on a ``reference``/``sublayer``
        LOP replaces that node's file path in place instead of building a second
        compose node, so a scene can be swapped as it develops. The node is the
        one under the cursor, else a selected one in the same network.

        Everything else — more than one asset in the drop, a material or texture,
        a non-LOP network, no compose node either way — leaves the target
        unarmed, and that drop builds a node exactly as before. The entry does
        NOT have to be USD already: a model's source format composes into the
        baked sidecar, resolved when the swap is consumed. Call after
        :meth:`set_drop_screen_pos` and before any node creation.
        """
        self._swap_target = None
        if len(entries or ()) != 1:
            return
        entry = entries[0]
        if entry.asset_type not in ('model', 'plant', 'atlas'):
            return
        if (self._drop_screen_pos is not None
                and _parm_field_drop_at_screen(self._drop_screen_pos)):
            node = _parm_field_swap_target(self._drop_screen_pos)
        else:
            net = self._lop_drop_target()
            if net is None:
                return
            node = _swap_target_node(_active_network_editor(), net,
                                     self._drop_net_pos)
        if node is not None:
            self._swap_target = node

    def _swap_usd_file(self, entry, renderer_name, use_absolute) -> bool:
        """Consume the armed swap: point the compose node at the file this entry
        would have composed — its own USD, or the baked sidecar one of a model's
        source formats bakes to — and take the asset's name with it. False
        (having done nothing) whenever no swap is armed, the node went away since
        the gesture, or the entry has no USD yet, so the drop then builds a node
        as usual."""
        node = self._swap_target
        self._swap_target = None
        if node is None:
            return False
        if entry.metadata.get('_force_material'):
            return False   # the drop asked for a material, not a geometry swap
        src = entry.metadata.get('file', '')
        usd = (src if _is_usd_file(src) else
               self.find_model_usd(entry, self._lop_material_renderer(renderer_name)))
        if not usd:
            return False
        try:
            # the write first: a locked filepath1 must fail with the node intact,
            # not after the other entries have already been cleared
            node.parm('filepath1').set(
                usd if use_absolute else self._relativize(usd, allow_spaces=True))
            self._collapse_usd_entries(node)
            _rename_swapped_asset(node, entry.name)
        except Exception:
            return False
        self._note_swap_breakage(entry, node)
        return True

    @staticmethod
    def _collapse_usd_entries(node):
        """A multi-entry compose node becomes ONE reference to the dropped file.
        The orphaned entries are cleared, not just hidden behind the count, so
        raising ``num_files`` again does not resurrect the old paths."""
        num_files = node.parm('num_files')
        try:
            count = max(1, int(num_files.eval())) if num_files is not None else 1
        except Exception:
            count = 1
        for index in range(2, count + 1):
            for stem in ('filepath', 'primpath'):
                parm = node.parm('{}{}'.format(stem, index))
                if parm is not None:
                    try:
                        parm.set('')
                    except Exception:
                        pass
        if num_files is not None and count > 1:
            num_files.set(1)

    def _note_swap_breakage(self, entry, node):
        """A swapped file leaves a downstream instance chain pointing at prims
        the new file does not have — silent zero instances. Say so in the footer
        when ANY branch stops matching; the root-shaped patterns have already
        been moved by then, so what is left is a genuine shape change."""
        for owner, parm in _downstream_pattern_parms(node):
            try:
                text = parm.evalAsString()
                stage = owner.stage()
            except Exception:
                continue
            if text.split() and not _pattern_still_resolves(stage, text):
                self._note('{}: file swapped — the instance setup below it no '
                           'longer matches anything'.format(entry.name))
                return

    def _apply_drop_world_pos(self, node):
        """Translate a viewport-dropped /obj container to the ray-hit point."""
        if self._drop_world_pos is None:
            return
        try:
            # ponytail: fixed 1.5m world-X fan for batches; upgrade = bbox-width spacing
            pos = self._drop_world_pos + hou.Vector3(self._world_drop_index * 1.5, 0, 0)
            node.parmTuple('t').set(pos)
            self._world_drop_index += 1
        except Exception:
            pass

    def _apply_drop_world_pos_lop(self, net_pwd, node, primpattern=None,
                                  world_index=None):
        """Insert an xform LOP after *node*, translated to the viewport ray-hit
        point. Returns the new terminal node, or *node* unchanged when there's
        no world position to apply (non-viewport drop, or no geometry hit)."""
        if self._drop_world_pos is None:
            return node
        try:
            xform = net_pwd.createNode('xform', node.name() + '_xform')
            xform.setInput(0, node)
            if primpattern is not None:
                xform.parm('primpattern').set(primpattern)
            index = self._world_drop_index if world_index is None else world_index
            pos = self._drop_world_pos + hou.Vector3(index * 1.5, 0, 0)
            xform.parmTuple('t').set(pos)
            if world_index is None:
                self._world_drop_index += 1
            node.setDisplayFlag(False)
            return xform
        except hou.OperationInterrupted:
            raise
        except Exception:
            return node

    def _viewport_drop_target(self):
        """viewport_drop.pick_target_at_drop's 4-tuple for the viewport-drop
        cursor; (None, None, '', -1) for a non-viewport drop."""
        if not self._drop_is_viewport or self._drop_viewer is None or self._drop_screen_pos is None:
            return None, None, '', -1
        from . import viewport_drop
        try:
            return viewport_drop.pick_target_at_drop(
                self._drop_viewer, self._drop_screen_pos,
                whole=getattr(self, '_drop_whole_object', False))
        except Exception:
            return None, None, '', -1

    def _material_assign_obj_targets(self):
        """OBJ nodes to assign a dropped material's shop_materialpath onto:
        the viewport-picked node if the drop was a viewport drop and it has
        the parm, else the existing selection-based targets. A viewport pick
        also stashes its component pattern for _apply_shot_materialpath."""
        kind, picked, pattern, prim = self._viewport_drop_target()
        if kind == 'obj' and picked is not None and picked.parm('shop_materialpath') is not None:
            self._drop_obj_component = (picked, pattern, prim)
            return [picked]
        return self._selected_obj_geo_with_parm('shop_materialpath')

    @staticmethod
    def _register_lop_material(matlib, mat_node):
        """Register a newly-added material VOP subnet in an existing
        materiallibrary's ``materials`` multiparm.

        A materiallibrary only authors USD Material prims for subnets listed
        there — once any material has been registered (by us or by the user's
        own Auto-fill), later additions are never picked up automatically and
        silently never appear on the stage. Safe/idempotent to call on a
        freshly-created library too.
        """
        try:
            if matlib.type().name() != 'materiallibrary':
                return
            name = mat_node.name()
            count_parm = matlib.parm('materials')
            if count_parm is None:
                return
            count = count_parm.eval()
            for i in range(1, count + 1):
                p = matlib.parm('matnode{}'.format(i))
                if p is not None and p.evalAsString() == name:
                    return  # already registered
            first_slot = matlib.parm('matnode1')
            if count == 1 and first_slot is not None and not first_slot.evalAsString():
                idx = 1
            else:
                idx = count + 1
                count_parm.set(idx)
            matlib.parm('matnode{}'.format(idx)).set(name)
            assign_parm = matlib.parm('assign{}'.format(idx))
            if assign_parm is not None:
                assign_parm.set(False)  # we always wire a dedicated assignmaterial downstream
        except Exception:
            pass

    _BATCH_OFFSET_X = 3.0

    def _advance_entry_drop_pos(self):
        """Compute this entry's drop position once and advance the batch
        fan-out index — called at the top of ``load`` / ``load_material_only``,
        once per asset. Every placement within the entry then reads the same
        cursor-derived position via :meth:`_drop_pos_in_network`, so a loader
        that resolves the position more than once (matlib + material, obj-vs-sop
        branches) can no longer double-consume the index and drift the node.
        Successive entries still fan out rightward by one offset each.
        """
        if self._drop_net_pos is None:
            self._cur_drop_pos = None
            return
        try:
            self._cur_drop_pos = hou.Vector2(
                self._drop_net_pos[0] + self._drop_index * self._BATCH_OFFSET_X,
                self._drop_net_pos[1])
            self._drop_index += 1
        except Exception:
            self._cur_drop_pos = None

    def _drop_pos_in_network(self):
        """Return this entry's drop position in network coordinates, or None.

        Stable across every call within a single asset load — the value is
        snapshotted once per entry by :meth:`_advance_entry_drop_pos` from the
        network-space cursor captured at drop start, so node creation can't
        shift it and repeated reads don't fan the node rightward.
        """
        return self._cur_drop_pos

    def begin_batch(self, replace_selected=False, single_usd_node=None):
        """Start a batch load — subsequent LOP material drops share one library.

        *replace_selected* arms the replace-selected-containers gesture (Shift
        held at the drop/load); without it selected materials are never touched.
        """
        from . import viewport_thumbs
        viewport_thumbs.suspend()
        self._in_batch = True
        self._batch_single_usd_node = single_usd_node
        self._batch_sop_import_mode = None
        self.import_notes = []
        self._lop_material_parent = None
        self._palette_export_mode = None
        self._drop_index = 0
        self._cur_drop_pos = None
        self._batch_matlib_before = None
        self._renderer_unavailable = None
        self._batch_obj_materials = set()
        self._replace_selected = replace_selected
        # Snapshotted lazily by _next_replace_target on the first armed entry.
        self._sel_replace_queue = None
        self._stayed_remote = []
        self._snapshot_drop_network_box()

    def end_batch(self):
        """End the batch and clear any cached LOP material parent."""
        try:
            self._add_batch_nodes_to_drop_network_box()
            self._reveal_batch_materials()
        finally:
            self._in_batch = False
            self._batch_single_usd_node = None
            self._batch_sop_import_mode = None
            self._lop_material_parent = None
            self._batch_matlib_before = None
            self._batch_obj_materials = set()
            self._drop_box_parent = None
            self._drop_box_before = None
            from . import viewport_thumbs
            viewport_thumbs.resume()

    def _reveal_batch_materials(self):
        """A drop that lands materials inside a library the user wasn't viewing
        leaves them at a fixed origin that may be off-screen; shift them to the
        library's last-viewed interior centre so diving in lands on them.

        Gated to a genuine drop onto a DIFFERENT network than the library
        (``_DROP_NET_PWD`` set and != matlib): a button load has no cursor, and
        a drop straight into the library already placed at the cursor — both
        must be left alone. Only fires when the new materials are actually
        off-screen, so existing visible content isn't disturbed.
        """
        matlib = self._lop_material_parent
        before = self._batch_matlib_before
        if matlib is None or before is None or _DROP_NET_PWD is None:
            return
        try:
            if _DROP_NET_PWD == matlib:
                return
            new = [c for c in matlib.children() if c not in before]
            if not new:
                return
            pane = _active_network_editor()
            if pane is None or pane.pwd() != matlib:
                return
            bounds = pane.visibleBounds()
            mn, mx = bounds.min(), bounds.max()
            if any(mn[0] <= n.position()[0] <= mx[0]
                   and mn[1] <= n.position()[1] <= mx[1] for n in new):
                return
            centre = bounds.center()
            _place_new_nodes(matlib, before, hou.Vector2(centre[0], centre[1]))
        except Exception:
            pass

    def note_renderer_unavailable(self, err):
        """Record a RendererUnavailableError that propagated out of the loader
        (a material/texture-only load, which has no geometry to keep)."""
        self._renderer_unavailable = err

    def pop_renderer_unavailable(self):
        """Return (and clear) a RendererUnavailableError recorded during the
        batch, so the panel can show one 'material skipped' message after."""
        err = self._renderer_unavailable
        self._renderer_unavailable = None
        return err

    def _note(self, text: str) -> None:
        """Record something this import could not do (or did differently); the
        panel shows the batch's notes in the footer — never a popup."""
        if text not in self.import_notes:
            self.import_notes.append(text)

    def pop_import_notes(self):
        notes = self.import_notes
        self.import_notes = []
        return notes

    def pop_stayed_remote(self):
        """Return (and clear) resolved file paths recorded during the batch
        that did not end up locally present (missing or online-only) — the
        post-load 'stayed remote' report (availability report item 4).
        Scope: serialized node-tree textures; USD-internal references are the
        report's stated ceiling (no reference-following)."""
        paths = self._stayed_remote
        self._stayed_remote = []
        return paths

    def _snapshot_drop_network_box(self):
        self._drop_box_parent = None
        self._drop_box_before = None
        box = self._drop_network_box
        if box is None:
            return
        try:
            parent = box.parent()
            self._drop_box_parent = parent
            self._drop_box_before = set(parent.children())
        except Exception:
            self._drop_box_parent = None
            self._drop_box_before = None

    def _add_batch_nodes_to_drop_network_box(self):
        box = self._drop_network_box
        parent = self._drop_box_parent
        before = self._drop_box_before
        if box is None or parent is None or before is None:
            return
        try:
            new_nodes = [node for node in parent.children()
                         if node not in before]
        except Exception:
            return
        for node in new_nodes:
            try:
                add_item = getattr(box, 'addItem', None)
                if add_item is not None:
                    add_item(node)
                else:
                    box.addNode(node)
            except Exception:
                pass

    def _resolve_batch_matlib(self, lop_ctx):
        """Return a ``materiallibrary`` LOP, reusing the batch-cached one.

        When a batch is active (``begin_batch`` … ``end_batch``), the first
        call resolves via :func:`resolve_lop_material_parent` and caches the
        result; subsequent calls reuse it so multiple drops land in the same
        library.  Outside a batch, always creates/resolves fresh.
        """
        if self._in_batch and self._lop_material_parent is not None:
            try:
                _ = self._lop_material_parent.path()
                return self._lop_material_parent
            except Exception:
                self._lop_material_parent = None
        matlib = resolve_lop_material_parent(lop_ctx)
        if self._in_batch:
            self._lop_material_parent = matlib
            try:
                self._batch_matlib_before = (
                    set(matlib.children()) if matlib is not None else None)
            except Exception:
                self._batch_matlib_before = None
        return matlib

    def _resolve_mat_parent(self, name: str, ne_ctx, append_to_selected: bool = True):
        """Return the parent network for a standalone material drop based on preferences.

        Returns None when the builder should fall back to its own resolution —
        i.e. build directly / drop to /mat. In 'current' placement: a selected
        matnet in the network wins (append into it); otherwise SOP context
        builds a per-asset matnet inside the geo and OBJ context falls back to
        /mat.
        """
        if self._matnet_placement == 'global':
            return None
        try:
            if ne_ctx is not None and ne_ctx.type().name() == 'matnet':
                return None
        except Exception:
            pass
        if self._matnet_placement == 'obj':
            try:
                obj = hou.node('/obj')
                return obj.node('matnet') or obj.createNode(
                    'matnet', 'matnet', run_init_scripts=False)
            except Exception:
                return None
        from .hou_context import is_sop_context, is_obj_context
        if self._matnet_placement == 'current':
            if append_to_selected:
                selected = self._selected_matnet_in(ne_ctx)
                if selected is not None:
                    return selected
            if is_obj_context(ne_ctx):
                return None
        if is_sop_context(ne_ctx):
            try:
                safe = re.sub(r'[^A-Za-z0-9_]', '_', name)
                node_name = 'matnet_' + safe
                return ne_ctx.node(node_name) or ne_ctx.createNode(
                    'matnet', node_name, run_init_scripts=False)
            except Exception:
                return None
        return None

    def _selected_matnet_in(self, ne_ctx):
        """A selected `matnet` directly inside *ne_ctx*, or None — so a material
        drop appends into a matnet you've selected instead of spawning a new one.
        Only `matnet` (a container) qualifies; a `redshift_vopnet`/`octane_vopnet`
        is a leaf material and rejects a nested vopnet child."""
        if ne_ctx is None:
            return None
        try:
            for n in hou.selectedNodes():
                if n.parent() == ne_ctx and n.type().name() == 'matnet':
                    return n
        except Exception:
            pass
        return None

    def _selected_material_containers(self, ne_ctx):
        """Selected renderer material containers an import replaces in-place
        instead of creating a sibling: directly inside *ne_ctx*, or inside a
        materiallibrary of *ne_ctx* — a viewport drop pins ctx to the LOP
        network, one level above the selected material."""
        if ne_ctx is None:
            return []
        try:
            selected = hou.selectedNodes()
        except Exception:
            return []
        found = []
        for n in selected:
            # Per-node guard: one stale (deleted) selected node must not
            # discard the still-valid containers.
            try:
                if n.parent() == ne_ctx and _is_material_container(n):
                    found.append(n)
                    continue
                par = n.parent()
                if (par is not None and par.parent() == ne_ctx
                        and par.type().name() == 'materiallibrary'
                        and _is_material_container(n)):
                    found.append(n)
            except Exception:
                continue
        return found

    def _next_replace_target(self, ne_ctx):
        """Zip semantics: each armed batch entry consumes ONE selected
        container, in network reading order (top-to-bottom, left-to-right —
        hou.selectedNodes() order is arbitrary for box-selects); leftover
        entries import as new and leftover containers stay untouched. The
        queue is snapshotted on the first armed entry, so the rebuilds'
        re-selection can't pollute it."""
        if not self._replace_selected:
            return None
        if self._sel_replace_queue is None:
            def _reading_order(n):
                try:
                    pos = n.position()
                    return (-pos[1], pos[0])
                except Exception:
                    return (0.0, 0.0)
            self._sel_replace_queue = sorted(
                self._selected_material_containers(ne_ctx), key=_reading_order)
        return self._sel_replace_queue.pop(0) if self._sel_replace_queue else None

    def register_renderer(self, builder: MaterialBuilder):
        self._builders[builder.renderer_name] = builder

    def set_import_settings(self, settings: dict):
        """Override per-format import chain settings. Falls back to _DEFAULT_IMPORT_SETTINGS."""
        self._import_settings = settings

    def set_matnet_placement(self, placement: str):
        self._matnet_placement = placement

    def set_import_into_active_geo(self, enabled: bool):
        self._import_into_active_geo = enabled

    def configure(self, cfg: dict, headless: bool = False) -> None:
        """Every user pref the loader honours, from a user_libraries.json-shaped
        dict. The panel and usd_catalog.headless_loader both go through here so
        a new pref cannot land in one and not the other."""
        self.set_import_settings(cfg.get('import_settings', {}))
        # 0.2.0: Current-Network forced once onto pre-bump configs; the panel re-saves with the flag
        self.set_matnet_placement(cfg.get('matnet_placement', 'current')
                                  if cfg.get('matnet_default_bumped') else 'current')
        self.set_import_into_active_geo(cfg.get('import_into_active_geo', True))
        self.set_bump_mode(cfg.get('bump_mode', 'normal_substitute'))
        self.set_material_type(cfg.get('default_material_type', 'openpbr'))
        self._prefer_mtlx_builder = bool(cfg.get('prefer_mtlx_builder', False))
        self.set_use_absolute_paths(cfg.get('use_absolute_paths', False))
        self.set_uv_mode(cfg.get('uv_mode', 'uv'))
        self.set_mat_path_relative(cfg.get('mat_path_relative', True))
        self.set_simple_import(cfg.get('simple_import', False))
        mode = cfg.get('sop_geo_import_mode')
        if mode is None:
            mode = 'simple' if cfg.get('simple_import', False) else 'ask'
        self.set_sop_geo_import_mode(mode)
        self.set_split_pieces(cfg.get('split_pieces', 'sop'))
        self.set_usd_import_mode(cfg.get('usd_import_mode', 'auto'))
        self.set_usd_compose_mode(cfg.get('usd_compose_mode', 'reference'))
        self.set_combine_crowd_references(cfg.get('combine_crowd_references', True))
        self.set_proxy_reduce_pct(int(cfg.get('proxy_reduce_pct', 20)))
        self.set_prefer_cached_usd(cfg.get('prefer_cached_usd', True))
        # headless bakes stay in the asset folder: no scene-bound paths, no unsaved-hip prompt
        self.set_usd_cache_to_hip(False if headless else cfg.get('usd_cache_to_hip', False))
        self.set_usd_renderer_suffix(cfg.get('usd_renderer_suffix', True))
        self.set_cleanup_after_bake(cfg.get('cleanup_after_bake', True))
        self.set_ask_scatter_pieces(cfg.get('ask_scatter_pieces', False))
        self.set_default_instance_method(cfg.get('default_instance_method', DEFAULT_INSTANCE_METHOD))
        self.set_instancing_sop_mode(cfg.get('instancing_sop_mode', DEFAULT_SOP_MODE))
        self.set_material_assign_attr(cfg.get('material_assign_attr', 'shop_materialpath'))

    def set_mat_path_relative(self, enabled: bool):
        """When True, material SOP shop_materialpath uses a relative node path."""
        self._mat_path_relative = enabled

    def set_simple_import(self, enabled: bool):
        """When True, geometry imports are just the single loader SOP —
        no unpackusd, xform, attribdelete, material, matchsize, or OUT null."""
        self._simple_import = bool(enabled)

    def set_sop_geo_import_mode(self, mode: str):
        """'ask' (popup menu on drop) | 'simple' (loader node only) | 'full' (full chain)."""
        val = str(mode or 'ask').strip().lower()
        self._sop_geo_import_mode = val if val in ('ask', 'simple', 'full') else 'ask'

    def _prompt_sop_geo_import_mode(self, entry: AssetEntry, ext: str) -> str:
        """Return 'simple', 'full', or '' (cancelled) for a SOP geo import."""
        override = (entry.metadata or {}).get('_sop_import_mode')
        if override:
            val = str(override).strip().lower()
            if val in ('cancel', 'none', 'abort'):
                return ''
            if val in ('simple', 'full'):
                return val

        if self._sop_geo_import_mode in ('simple', 'full'):
            return self._sop_geo_import_mode
        if self._simple_import:
            return 'simple'
        if self._batch_sop_import_mode in ('simple', 'full'):
            return self._batch_sop_import_mode

        try:
            ui_ok = bool(hou.isUIAvailable())
        except Exception:
            ui_ok = False
        if not ui_ok:
            return 'simple' if self._simple_import else 'full'

        if ext in ('.usd', '.usdc', '.usda', '.usdz'):
            simple_lbl = 'Simple Import (USD Import only)'
        elif ext == '.abc':
            simple_lbl = 'Simple Import (Alembic SOP only)'
        elif ext in ('.gltf', '.glb'):
            simple_lbl = 'Simple Import (glTF SOP only)'
        else:
            simple_lbl = 'Simple Import (File SOP only)'

        try:
            try:
                from PySide6.QtWidgets import QMenu
                from PySide6.QtGui import QCursor
            except ImportError:
                from PySide2.QtWidgets import QMenu
                from PySide2.QtGui import QCursor
            from .theme import theme

            parent_win = None
            with contextlib.suppress(Exception):
                parent_win = hou.qt.mainWindow()
            menu = QMenu(parent_win)
            menu.setStyleSheet(theme.popup_menu_style())

            act_simple = menu.addAction(simple_lbl)
            act_full = menu.addAction('Full Import (Transform 0.01 + Clean)')
            pos = QCursor.pos()
            chosen = menu.exec(pos) if _PYSIDE6_AL else menu.exec_(pos)
            if chosen is act_simple:
                choice = 'simple'
            elif chosen is act_full:
                choice = 'full'
            else:
                return ''
            if getattr(self, '_in_batch', False):
                self._batch_sop_import_mode = choice
            return choice
        except Exception:
            return 'full'

    def _try_swap_geo_node(self, entry: AssetEntry, renderer_name: str, use_absolute: bool) -> bool:
        """When dropping a geo file directly onto an existing file/usdimport/alembic/gltf/reference
        node (or its Parameter Pane), replace its file path with the $VAR-relativized path."""
        if entry is None or (entry.metadata or {}).get('_force_material'):
            return False
        if entry.asset_type not in ('model', 'plant'):
            return False
        src_path = (entry.metadata or {}).get('file', '')
        if not src_path:
            return False
        hit = self._drop_hit_node()
        if hit is None:
            return False
        parm = _find_geo_file_parm(hit)
        if parm is None:
            return False
        try:
            if parm.isLocked():
                return False
        except Exception:
            pass
        path_val = src_path if use_absolute else self._relativize(src_path, allow_spaces=True)
        try:
            with hou.undos.group('SoulAssetLib: Replace File Path'):
                parm.set(path_val)
            self._set_status_msg(f'Updated {hit.name()}.{parm.name()} \u2192 {path_val}')
            return True
        except Exception:
            return False

    def set_split_pieces(self, mode: str):
        """'off' | 'sop' (one blast -> OUT_<piece> branch per piece beside the merged
        stream) | 'obj' (additionally one geo per piece in a `<asset>_pieces` subnet)."""
        self._split_pieces = mode if mode in ('sop', 'obj') else 'off'

    def set_usd_import_mode(self, mode: str):
        """'auto' | 'bake' | 'sopcreate' | 'component_builder' — how non-USD geo lands in a LOPs context."""
        if mode not in ('auto', 'bake', 'sopcreate', 'component_builder'):
            mode = 'auto'
        self._usd_import_mode = mode

    def set_usd_compose_mode(self, mode: str):
        """'reference' | 'sublayer' — how baked/native USDs compose into the stage."""
        if mode not in ('reference', 'sublayer'):
            mode = 'reference'
        self._usd_compose_mode = mode

    def set_proxy_reduce_pct(self, pct: int):
        """Proxy polyreduce percentage for Component Builder USD bake (1-100)."""
        self._proxy_reduce_pct = max(1, min(100, int(pct)))

    def set_prefer_cached_usd(self, value: bool):
        """When True, reference a fresh baked .usd cache directly instead of
        rebuilding the Component Builder chain."""
        self._prefer_cached_usd = value

    def set_usd_cache_to_hip(self, value: bool):
        """When True, USD caches are written under `$HIP/usd/<stem>/...`
        instead of next to the source asset. Useful for scenes the user
        plans to collect/copy later."""
        self._usd_cache_to_hip = bool(value)

    def set_usd_renderer_suffix(self, value: bool):
        self._usd_renderer_suffix = bool(value)

    def set_cleanup_after_bake(self, value: bool):
        """When True, destroy Component Builder nodes after a successful
        bake and leave only the reference/sublayer."""
        self._cleanup_after_bake = bool(value)

    def set_combine_crowd_references(self, value: bool):
        """When True, a merged crowd lists every member on ONE multi-entry
        `reference`/`sublayer` LOP instead of one file node each into a merge.
        Falls back to the merge when no single node fits: a live chain, a Loop
        clip, or members that don't all compose the same way."""
        self._combine_crowd_references = bool(value)

    def _is_untitled_scene(self) -> bool:
        """True if the current .hip has never been saved — `$HIP` then
        resolves to the user's home directory which is a useless cache
        location."""
        try:
            if hou.hipFile.basename() == 'untitled.hip':
                return True
            path = hou.hipFile.path() or ''
            return not os.path.isfile(path)
        except Exception:
            return False

    def _warn_untitled_once(self):
        if getattr(self, '_warned_untitled_session', False):
            return
        self._warned_untitled_session = True
        try:
            hou.ui.displayMessage(
                "Scene isn't saved — USD caches will go next to the asset source.",
                help='Your preference caches under $HIP, which needs a saved '
                     'scene. Save the scene to cache with the project.',
                severity=hou.severityType.Message)
        except Exception:
            pass

    def _cache_root(self, fallback_dir: str) -> str:
        if self._usd_cache_to_hip and self._is_untitled_scene():
            self._warn_untitled_once()
            return fallback_dir
        return cache_root(fallback_dir, self._usd_cache_to_hip)

    def _resolve_alt_cache_choice(self, alt_path: str) -> str:
        """Return 'use' | 'rebake' | 'cancel' for a cache found at the
        alternate (non-preferred) root. Prompts the user the first time
        per session; remembers positive choices so subsequent loads don't
        nag. Cancel is intentionally NOT remembered."""
        if self._alt_cache_choice is not None:
            return self._alt_cache_choice
        pref_label = ('$HIP' if (self._usd_cache_to_hip
                                 and not self._is_untitled_scene())
                      else 'asset source folder')
        try:
            btn = hou.ui.displayMessage(
                'A USD cache exists at:\n  {}\n\n'
                'but your preference is to cache at the {}.\n\n'
                'Use the existing cache, or re-bake to the preferred location?\n\n'
                '(Your choice will be remembered for this session.)'.format(
                    alt_path, pref_label),
                buttons=('Use existing cache', 'Re-bake to preferred', 'Cancel'),
                default_choice=0,
                close_choice=2,
                severity=hou.severityType.Message,
                title='USD Cache Location')
        except Exception:
            return 'use'
        choice = ('use', 'rebake', 'cancel')[btn]
        if choice != 'cancel':
            self._alt_cache_choice = choice
        return choice

    def _candidate_cache_roots(self, src_dir: str) -> list:
        # Untitled scenes treat source dir as preferred (avoid writing to the user home directory).
        return candidate_cache_roots(
            src_dir, self._usd_cache_to_hip and not self._is_untitled_scene())

    def set_bump_mode(self, mode: str):
        """'normal_substitute' — wire bump as bump-to-normal; 'displacement' — wire as displacement."""
        self._bump_mode = mode

    def set_material_type(self, mat_type: str):
        """'standard' — historic Standard Surface; 'openpbr' — OpenPBR variant per renderer."""
        self._material_type = mat_type

    def set_use_absolute_paths(self, on: bool):
        """Mirrors the panel's Force Absolute File Paths pref — the material bake
        reads it directly so the path mode lands in the freshness stamp."""
        self._use_absolute_paths = bool(on)

    @staticmethod
    def _apply_renderer_obj_properties(geo_node, renderer_name: str):
        """No-op for Karma (uses LOPs for rendering with no OBJ-level spare parms)."""
        return

    def set_uv_mode(self, mode: str):
        """'uv' — standard UV tiling; 'triplanar' — world-space triplanar projection."""
        self._uv_mode = mode

    def set_material_assign_attr(self, attr: str) -> None:
        self._material_assign_attr = attr

    def set_path_roots(self, roots: list):
        """Set (raw_prefix, expanded_prefix) pairs for path relativization.

        These are tried before the static _PATH_ENV_VARS list, so a path
        configured as '$STUDIO/...' in the UI produces '$STUDIO/...' in SOPs
        rather than whatever env var happens to match first.

        """
        self._extra_roots = list(roots)

    def _library_use_absolute(self, entry, fallback):
        source = entry.folder_path or entry.metadata.get('file', '')
        for raw, folder in sorted(self._extra_roots, key=lambda value: len(value[1]), reverse=True):
            try:
                relative = os.path.relpath(source, folder)
            except ValueError:
                continue
            if relative != os.pardir and not relative.startswith(os.pardir + os.sep):
                return not raw.startswith('$')
        return fallback

    def _relativize(self, path: str, allow_spaces: bool = False) -> str:
        input_has_space = ' ' in path
        try:
            hip_root = hou.text.expandString('$HIP') or ''
        except Exception:
            hip_root = ''

        for raw, expanded in sorted(
                (r for r in self._extra_roots if r[1]),
                key=lambda r: len(os.path.normpath(r[1])), reverse=True):
            norm_root = os.path.normpath(expanded)
            norm_file = os.path.normpath(path)
            try:
                rel = os.path.relpath(norm_file, norm_root)
            except ValueError:
                continue
            if rel == os.pardir or rel.startswith(os.pardir + os.sep):
                continue
            if raw.startswith('$'):
                prefix = raw.rstrip('/\\').replace('\\', '/')
                result = prefix if rel == '.' else '{}/{}'.format(prefix, rel.replace('\\', '/'))
                if allow_spaces or ' ' not in result or input_has_space:
                    return result
            else:
                # Library root stored as an absolute path → keep the dropped
                # path absolute rather than leaking into a generic $ENV root.
                return norm_file.replace('\\', '/')
        if hip_root and allow_spaces:
            try:
                rel = os.path.relpath(os.path.normpath(path),
                                      os.path.normpath(hip_root))
                if rel != os.pardir and not rel.startswith(os.pardir + os.sep):
                    return '$HIP' if rel == '.' else '$HIP/' + rel.replace('\\', '/')
            except ValueError:
                pass

        result = _to_relative_path(path, allow_spaces=allow_spaces)
        if not result.startswith('$'):
            try:
                from .library_folder_dialog import relativize_path_to_library_var
                v = relativize_path_to_library_var(path)
                if v and v.startswith('$'):
                    if allow_spaces or ' ' not in v or input_has_space:
                        return v
            except Exception:
                pass
        if not allow_spaces and ' ' in result and not input_has_space:
            return path.replace('\\', '/')
        return result

    def _source_library_raw(self, entry) -> str:
        """Libraries-tab value of the configured library that owns this entry's
        source file (the most-specific configured root containing it), or '' if
        none. Drives how a serialized material's textures are re-rooted: the
        library you drop *from* dictates the path form, not where each texture
        physically lives."""
        try:
            src = entry.metadata.get('file', '') or ''
        except Exception:
            src = ''
        if not src:
            return ''
        norm_src = os.path.normpath(src)
        best_len, best_raw = -1, ''
        for raw, expanded in self._extra_roots:
            if not expanded:
                continue
            norm_root = os.path.normpath(expanded)
            try:
                rel = os.path.relpath(norm_src, norm_root)
            except ValueError:
                continue
            if rel.startswith('..'):
                continue
            if len(norm_root) > best_len:
                best_len, best_raw = len(norm_root), raw
        return best_raw

    def _reroot_serialized_textures(self, top_nodes, allow_spaces=False, source_root_raw=""):
        """Saved node parameter strings are restored verbatim."""
        return

    def _pull_file(self, remote: str, local: str, abort=None, progress=None) -> bool:
        """Copy remote->local atomically (temp in dest dir, then os.replace) so an
        interrupted/failed copy never leaves a truncated file that later reads as
        'cached'. *abort()* is polled per chunk; *progress(nbytes)* reports each
        chunk written. Returns True on success, False on failure or abort."""
        import shutil
        if not remote or not os.path.exists(remote):
            return False
        dest_dir = os.path.dirname(local)
        tmp = ''
        try:
            os.makedirs(dest_dir, exist_ok=True)
            # Unique suffix — two panels pulling the same asset must not share a temp file.
            tmp = os.path.join(
                dest_dir,
                f".{os.path.basename(local)}.{os.getpid()}-{os.urandom(4).hex()}.soulassetlibtmp")
            with open(remote, 'rb') as src, open(tmp, 'wb') as dst:
                while True:
                    if abort is not None and abort():
                        raise _PullAborted()
                    chunk = src.read(_PULL_CHUNK)
                    if not chunk:
                        break
                    dst.write(chunk)
                    if progress is not None:
                        progress(len(chunk))
            shutil.copystat(remote, tmp)
            os.replace(tmp, local)
            return True
        except _PullAborted:
            if tmp:
                with contextlib.suppress(OSError):
                    os.remove(tmp)
            return False
        except Exception as e:
            debug_log.exc('cache_copy', always=True, remote=remote, local=local)
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            return False

    def online_only_files(self, entries):
        """Concrete online-only (cloud placeholder) member paths across *entries*
        plus their total byte size. Shared by ensure_local (modal hydrate before
        load) and the panel's silent prefetch — one source of 'what's online-only'
        so both agree. Collapsed seq/UDIM report a $F/<UDIM> template that never
        exists, so we enumerate the concrete members (mirrors _ensure_cached)."""
        paths = []
        seen = set()
        total = 0
        for e in entries:
            lib = getattr(e, 'library', None)
            if lib is None:
                continue
            try:
                files = lib.get_asset_files(e)
            except Exception:
                continue
            members = (e.metadata or {}).get('members') or list((files or {}).values())
            for raw in members:
                if not raw:
                    continue
                p = os.path.normpath(raw)
                if p in seen or not fs_utils.is_online_only(p):
                    continue
                try:
                    total += os.lstat(p).st_size
                except OSError:
                    continue
                seen.add(p)
                paths.append(p)
        return paths, total

    def ensure_local(self, entries) -> bool:
        """Hydrate in-place online-only (cloud placeholder) files for *entries*
        before load — off the main thread, with one cancelable progress dialog
        for the whole batch — so Houdini never reads a half-downloaded file and a
        stalled provider can't freeze the UI. Returns True to proceed, False if
        the user cancelled. No-op (no dialog) when nothing is online-only, i.e.
        the normal local / NAS case (NAS files aren't placeholders; the remote
        pull stays in _ensure_cached)."""
        paths, total = self.online_only_files(entries)
        if not paths:
            return True
        if getattr(self, '_hydrating', False):
            return False   # already downloading — refuse re-entry

        try:
            from PySide6.QtCore import Qt as _Qt, QEventLoop
        except ImportError:
            from PySide2.QtCore import Qt as _Qt, QEventLoop
        from .ui_helpers import progress_dialog

        self._hydrating = True
        try:
            dlg = progress_dialog('Downloading {} file(s)…'.format(len(paths)), 100)
            # ApplicationModal (there's no panel widget to parent to here): blocks
            # input app-wide so a second load can't re-enter this nested event loop
            # with another worker while a download is in flight.
            dlg.setWindowModality(_Qt.ApplicationModal)
            dlg.setMinimumDuration(250)   # no flash for a quick/already-local hydrate
            dlg.setAutoClose(False)
            dlg.setAutoReset(False)
            dlg.setValue(0)

            worker = _HydrateWorker(paths, total)
            state = {'cancelled': False}

            def _on_progress(done, tot):
                dlg.setValue(int(done * 100 / tot) if tot else 100)
                dlg.setLabelText('Downloading… {:.0f} / {:.0f} MB'.format(
                    done / (1 << 20), tot / (1 << 20)))

            def _on_cancel():
                # QProgressDialog.close() (below) also fires canceled() — ignore it
                # once the hydrate is done so a normal finish isn't read as a cancel.
                if state.get('done'):
                    return
                state['cancelled'] = True
                worker.cancel()

            worker.progress.connect(_on_progress)
            dlg.canceled.connect(_on_cancel)

            loop = QEventLoop()
            worker.finished.connect(loop.quit)
            worker.start()
            loop.exec() if _PYSIDE6_AL else loop.exec_()
            state['done'] = True
            worker.wait()    # join the thread before its ref drops (no "destroyed while running")
            dlg.close()

            # Success = every file actually materialized. Re-checking is_online_only
            # covers a provider read-failure (the worker swallows the error) AND a
            # cancel that landed just after a full download — in both, trust the
            # bytes on disk, not the cancel flag. Proceeding with files still
            # online-only is the uncontrolled-read this whole step exists to prevent.
            still = [p for p in paths if fs_utils.is_online_only(p)]
            if not still:
                self._hydrating = False
                return self.ensure_local(entries)
            if not state['cancelled']:
                try:
                    import hou
                    hou.ui.displayMessage(
                        "Couldn't download {} file(s) — the remote / cloud source "
                        "may be offline. Nothing was loaded.".format(len(still)),
                        severity=hou.severityType.Warning,
                        title="SoulAssetLib On-Demand Cache")
                except Exception:
                    pass
            return False
        finally:
            self._hydrating = False

    def _nas_missing_jobs(self, entry, lib, local_root, remote_root):
        """(remote, local) copy pairs for *entry*'s files missing locally —
        the enumeration half of _ensure_cached. Raises if listing the remote
        asset files fails (caller decides warn vs skip)."""
        import copy
        # Enumerate against a remote-rooted view of the entry so providers that
        # re-scan the asset folder (GSG/Quixel/Fab) work even when nothing is
        # local yet; user libs (metadata channels) work the same way. Then mirror
        # each enumerated file to its local equivalent. Only files get_asset_files
        # reports are pulled — USD-internal / serialized-.json external refs are
        # not (see KNOWN_ISSUES).
        rentry = copy.copy(entry)
        rentry.folder_path = lib._swap_root(entry.folder_path, local_root, remote_root)
        rentry.metadata = lib._swap_root(entry.metadata, local_root, remote_root)
        rentry._obj_mtl_cache = getattr(entry, '_obj_mtl_remote_cache', None)
        remote_files = lib.get_asset_files(rentry)
        entry._obj_mtl_remote_cache = getattr(rentry, '_obj_mtl_cache', None)

        # A collapsed entry's get_asset_files value is a $F/<UDIM> template that
        # never exists on disk — pull its concrete members instead (non-template
        # values still come from get_asset_files for ordinary assets).
        candidates = [rp for rp in (remote_files or {}).values()
                      if rp and not _is_template_path(rp)]
        candidates += (rentry.metadata or {}).get('members', [])

        missing_jobs = []
        seen: set = set()
        for rp in candidates:
            if not rp:
                continue
            rp = os.path.normpath(rp)
            lp = os.path.normpath(lib._swap_root(rp, remote_root, local_root))
            if lp != rp and lp not in seen and not os.path.exists(lp):
                seen.add(lp)
                missing_jobs.append((rp, lp))
        return missing_jobs

    def missing_nas_jobs(self, entries):
        """(remote, local) NAS copy jobs missing locally across *entries* — for
        the panel's background pull queue. Soft on every failure (cache-off /
        unreachable / enumeration error → entry skipped): the load-time
        _ensure_cached backstop owns the warnings and the abort."""
        jobs = []
        seen: set = set()
        for entry in entries:
            lib = getattr(entry, 'library', None)
            if not lib or not hasattr(lib, '_cache_enabled') or not lib._cache_enabled():
                continue
            remote_root = lib._remote_root_expanded()
            if not remote_root or not lib.remote_reachable():
                continue
            try:
                missing = self._nas_missing_jobs(
                    entry, lib, os.path.normpath(lib.root), remote_root)
            except Exception:
                continue
            for rp, lp in missing:
                if lp not in seen:
                    seen.add(lp)
                    jobs.append((rp, lp))
        return jobs

    def _ensure_cached(self, entry: AssetEntry):
        lib = entry.library if entry else None
        if not lib or not hasattr(lib, '_cache_enabled') or not lib._cache_enabled():
            return

        local_root = os.path.normpath(lib.root)
        remote_root = lib._remote_root_expanded()
        if not remote_root:
            return

        if not lib.remote_reachable():
            # Warn only if something is actually missing locally.
            try:
                present = lib.get_asset_files(entry)
                # Collapsed entries report a $F/<UDIM> template that never exists on
                # disk; check the concrete members instead.
                check_vals = (entry.metadata or {}).get('members') or list(present.values())
                # bool(check_vals): an empty enumeration means the asset folder
                # couldn't be read (nothing cached) — all([]) is vacuously True,
                # which would wrongly pass an uncached asset as "all local".
                all_local = bool(check_vals) and all(
                    (not v) or os.path.exists(os.path.normpath(v))
                    for v in check_vals)
            except Exception:
                all_local = False
            if not all_local:
                try:
                    import hou
                    hou.ui.displayMessage(
                        f"Can't cache '{entry.name}' — the remote source is unreachable.\n"
                        "Check the remote / cloud source connection and try again.",
                        severity=hou.severityType.Warning, title="SoulAssetLib On-Demand Cache")
                except Exception:
                    pass
                # Source unreachable and not yet local — caller must not build a
                # node chain pointing at files that don't exist.
                return False
            return

        try:
            missing_jobs = self._nas_missing_jobs(entry, lib, local_root, remote_root)
        except Exception:
            try:
                import hou
                hou.ui.displayMessage(
                    f"Can't cache '{entry.name}' — listing the remote asset files failed.\n"
                    "Check the remote / cloud source connection and try again.",
                    severity=hou.severityType.Warning, title="SoulAssetLib On-Demand Cache")
            except Exception:
                pass
            # Caller must not build a node chain against files that never pulled.
            return False

        if not missing_jobs:
            return

        import hou
        num_files = len(missing_jobs)
        failed = False
        try:
            with hou.InterruptableOperation(
                    f"Caching {entry.name} locally...",
                    open_interrupt_dialog=True) as operation:
                for i, (remote, local) in enumerate(missing_jobs):
                    operation.updateProgress(float(i) / num_files)
                    if not self._pull_file(remote, local):
                        failed = True
        except Exception:
            # User cancelled (updateProgress raised) or the progress UI is
            # unavailable — stop. Atomic copy left no partials; next load retries.
            failed = True
        if failed:
            # Caller must not build a node chain pointing at files that never arrived.
            return False

    @staticmethod
    def _entry_is_atlas(entry: AssetEntry) -> bool:
        """True for a native atlas asset."""
        return entry.asset_type == 'atlas'

    def load(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False):
        use_absolute = self._library_use_absolute(entry, use_absolute)
        if self._ensure_cached(entry) is False:
            return
        if str(entry.metadata.get('file', '')).lower().endswith('.blend'):
            from soul_pipeline.blend_ui import for_import
            from dataclasses import replace
            source = entry.metadata['file']
            converted = for_import(source)
            if not converted:
                return
            new_meta = dict(entry.metadata or {})
            new_meta['file'] = converted
            new_meta['blend_source'] = source
            entry = replace(entry, asset_type='model', folder_path=os.path.dirname(converted),
                            metadata=new_meta)
        from .libraries import obj_mtl
        if obj_mtl.materials(entry)[2]:
            self._note('{}: some material settings could not be loaded. Check the material and texture paths.'.format(entry.name))
        self._advance_entry_drop_pos()
        try:
            if self._swap_usd_file(entry, renderer_name, use_absolute):
                return

            # Drop-target shortcut: inside a materiallibrary LOP, a plant/model
            # drop only makes sense as its material — geometry would land on the
            # wrong context anyway.
            if entry.asset_type in ('plant', 'model'):
                if _material_library_target():
                    self._load_material(entry, renderer_name,
                                        use_absolute=use_absolute)
                    return

            if entry.asset_type == 'material':
                return self._load_material(entry, renderer_name, use_absolute=use_absolute)
            elif entry.asset_type == 'pbr':
                return self._load_pbr(entry, renderer_name, use_absolute=use_absolute)
            elif entry.asset_type == 'hdri':
                return self._load_hdri(entry, renderer_name, use_absolute=use_absolute)
            elif entry.asset_type == 'model':
                return self._load_model(entry, renderer_name, use_absolute=use_absolute)
            elif entry.asset_type == 'plant':
                if entry.metadata.get('usd_vars'):
                    return self._load_usd_plant(entry, renderer_name, use_absolute=use_absolute)
                elif not entry.metadata.get('vars') and entry.metadata.get('file'):
                    return self._load_model(entry, renderer_name, use_absolute=use_absolute)
                else:
                    return self._load_plant(entry, renderer_name, use_absolute=use_absolute)
            elif entry.asset_type == 'atlas':
                # Atlases ship as texture sets meant for a flat carrier (leaf
                # cards, decals, ground debris). Route through the model loader
                # which creates a grid SOP and wires the atlas material to it
                # — turn-key plane + textures.
                return self._load_model(entry, renderer_name, use_absolute=use_absolute)
            elif entry.asset_type == 'texture':
                if self._entry_is_atlas(entry):
                    return self._load_model(entry, renderer_name, use_absolute=use_absolute)
                else:
                    return self._load_texture(entry, renderer_name, use_absolute=use_absolute)
            elif entry.asset_type == 'node_tree':
                return self._load_node_tree(entry)
            elif entry.asset_type == 'palette':
                return self._load_palette(entry, renderer_name)
            elif entry.asset_type == 'font':
                return self._load_font(entry, use_absolute=use_absolute)
            elif entry.asset_type == 'vector':
                return self._load_vector(entry, use_absolute=use_absolute)
            elif entry.asset_type == 'ies':
                return self._load_ies(entry, use_absolute=use_absolute)
            elif entry.asset_type == 'audio':
                return self._load_audio(entry, use_absolute=use_absolute)
            elif entry.asset_type == 'opencl':
                return self._load_opencl(entry, use_absolute=use_absolute)
        finally:
            # Transient per-load flag — consume even on failure/early-return so a
            # stale stamp can't misroute later loads or serialize into the scan cache.
            entry.metadata.pop('_force_material', None)

    def _entry_drop_path(self, entry: AssetEntry, use_absolute: bool) -> str:
        raw_path = (entry.metadata or {}).get('file', '')
        if not raw_path:
            return ''
        return raw_path if use_absolute else self._relativize(raw_path, allow_spaces=True)

    def _drop_hit_node(self):
        hit = _network_node_at_cursor(_active_network_editor(), self._drop_net_pos)
        if hit is None and self._drop_screen_pos is not None:
            hit = _parm_drop_target_node(self._drop_screen_pos)
        return hit

    @staticmethod
    def _set_status_msg(msg: str) -> None:
        import hou
        try:
            if hou.isUIAvailable():
                hou.ui.setStatusMessage(msg, severity=hou.severityType.Message)
        except Exception:
            pass

    def _load_sop_file_node(self, net, node_type: str, parm_name: str, entry: AssetEntry, path_val: str):
        before = set(net.children())
        node = net.createNode(node_type, _safe_node_name(entry.name))
        parm = node.parm(parm_name)
        if parm is not None:
            parm.set(path_val)
        _place_new_nodes(net, before, drop_pos=self._drop_net_pos, anchor=node)
        if not before:
            node.setDisplayFlag(True)
            node.setRenderFlag(True)
        node.setSelected(True, clear_all_selected=True)
        return node

    def _load_font(self, entry: AssetEntry, use_absolute: bool = False):
        """Drop a font file in OBJ or SOP context as a configured Font SOP, or
        update an existing Font SOP when dropped directly onto it."""
        import hou

        font_path = self._entry_drop_path(entry, use_absolute)
        if not font_path:
            return None

        hit = self._drop_hit_node()
        if hit is not None:
            try:
                if (hit.type().category() == hou.sopNodeTypeCategory()
                        and hit.type().name() == 'font'):
                    with hou.undos.group('SoulAssetLib: Update Font SOP'):
                        parm = hit.parm('file')
                        if parm is not None:
                            parm.set(font_path)
                    self._set_status_msg(f'Updated font on {hit.name()} to "{entry.name}".')
                    return hit
            except Exception:
                pass

        net = _network_editor_pwd()
        if net is None or net.path() == '/':
            net = hou.node('/obj')
        if net is None:
            return None

        cat = net.childTypeCategory()
        if cat == hou.sopNodeTypeCategory():
            with hou.undos.group('SoulAssetLib: Load Font'):
                return self._load_sop_file_node(net, 'font', 'file', entry, font_path)

        if cat == hou.objNodeTypeCategory():
            with hou.undos.group('SoulAssetLib: Load Font'):
                geo = net.createNode('geo', _safe_node_name(entry.name))
                _place_new_obj_node(net, geo, drop_pos=self._drop_net_pos)
                font_node = geo.createNode('font', _safe_node_name(entry.name))
                parm = font_node.parm('file')
                if parm is not None:
                    parm.set(font_path)
                font_node.setDisplayFlag(True)
                font_node.setRenderFlag(True)
                geo.setSelected(True, clear_all_selected=True)
            return font_node

        self._note('Drop font assets in /obj or inside a Geometry (SOP) network.')
        return None

    def _load_vector(self, entry: AssetEntry, use_absolute: bool = False):
        """Drop a vector file (.svg/.ai/.eps) in OBJ, SOP, or COP context, or
        update an existing File SOP/COP in place."""
        import hou

        vec_path = self._entry_drop_path(entry, use_absolute)
        if not vec_path:
            return None

        hit = self._drop_hit_node()
        if hit is not None:
            try:
                hcat = hit.type().category()
                hname = hit.type().name()
                if hcat == hou.sopNodeTypeCategory() and hname == 'file':
                    with hou.undos.group('SoulAssetLib: Update File SOP'):
                        parm = hit.parm('file')
                        if parm is not None:
                            parm.set(vec_path)
                    self._set_status_msg(f'Updated {hit.name()} to "{entry.name}".')
                    return hit
                if hcat == hou.copNodeTypeCategory() and hname == 'file':
                    with hou.undos.group('SoulAssetLib: Update File COP'):
                        parm = hit.parm('filename')
                        if parm is not None:
                            parm.set(vec_path)
                    self._set_status_msg(f'Updated {hit.name()} to "{entry.name}".')
                    return hit
            except Exception:
                pass

        net = _network_editor_pwd()
        if net is None or net.path() == '/':
            net = hou.node('/obj')
        if net is None:
            return None

        cat = net.childTypeCategory()
        if cat == hou.sopNodeTypeCategory():
            with hou.undos.group('SoulAssetLib: Load Vector'):
                return self._load_sop_file_node(net, 'file', 'file', entry, vec_path)

        if cat == hou.objNodeTypeCategory():
            with hou.undos.group('SoulAssetLib: Load Vector'):
                geo = net.createNode('geo', _safe_node_name(entry.name))
                _place_new_obj_node(net, geo, drop_pos=self._drop_net_pos)
                file_node = geo.createNode('file', _safe_node_name(entry.name))
                parm = file_node.parm('file')
                if parm is not None:
                    parm.set(vec_path)
                file_node.setDisplayFlag(True)
                file_node.setRenderFlag(True)
                geo.setSelected(True, clear_all_selected=True)
            return file_node

        if cat == hou.copNodeTypeCategory():
            with hou.undos.group('SoulAssetLib: Load Vector COP'):
                before = set(net.children())
                cop_node = net.createNode('file', _safe_node_name(entry.name))
                parm = cop_node.parm('filename')
                if parm is not None:
                    parm.set(vec_path)
                _place_new_nodes(net, before, drop_pos=self._drop_net_pos, anchor=cop_node)
                cop_node.setSelected(True, clear_all_selected=True)
            return cop_node

        self._note('Drop vector assets in /obj, a Geometry (SOP) network, or a COP network.')
        return None

    @staticmethod
    def _apply_ies_to_light(node, ies_path: str) -> bool:
        """Apply an IES profile path to a Solaris LOP light or OBJ hlight node."""
        # 1. Solaris LOP light (e.g. light::2.0 / Karma Light)
        ies_file_parm = node.parm('xn__inputsshapingiesfile_n8ahd')
        if ies_file_parm is None:
            for p in node.parms():
                pn = p.name()
                if 'shapingiesfile' in pn and '_control_' not in pn:
                    ies_file_parm = p
                    break
        if ies_file_parm is not None:
            en = node.parm('iesenable')
            if en is not None:
                en.set(1)
            ctrl = node.parm('xn__inputsshapingiesfile_control_ombhd')
            if ctrl is None:
                for p in node.parms():
                    if 'shapingiesfile_control' in p.name():
                        ctrl = p
                        break
            if ctrl is not None:
                try:
                    ctrl.set('set')
                except Exception:
                    pass
            ies_file_parm.set(ies_path)
            return True

        # 2. OBJ hlight / custom light with areamap or ies parm
        for pname in ('areamap', 'ies_file', 'ies', 'ies_map', 'profile'):
            p = node.parm(pname)
            if p is not None:
                p.set(ies_path)
                return True
        return False

    def _load_ies(self, entry: AssetEntry, use_absolute: bool = False):
        """Drop an IES profile in /stage (LOP) or /obj as a light, or apply it
        to an existing light node when dropped directly onto one."""
        import hou

        ies_path = self._entry_drop_path(entry, use_absolute)
        if not ies_path:
            return None

        hit = self._drop_hit_node()
        if hit is not None:
            try:
                with hou.undos.group('SoulAssetLib: Apply IES Profile'):
                    applied = self._apply_ies_to_light(hit, ies_path)
                if applied:
                    self._set_status_msg(f'Applied IES "{entry.name}" to {hit.name()}.')
                    return hit
            except Exception:
                pass

        net = _network_editor_pwd()
        if net is None or net.path() == '/':
            net = hou.node('/stage') or hou.node('/obj')
        if net is None:
            return None

        cat = net.childTypeCategory()
        if cat == hou.lopNodeTypeCategory():
            with hou.undos.group('SoulAssetLib: Load IES Light'):
                before = set(net.children())
                lgt_type = 'light::2.0' if hou.lopNodeTypeCategory().nodeType('light::2.0') else 'light'
                lgt = net.createNode(lgt_type, _safe_node_name(entry.name))
                self._apply_ies_to_light(lgt, ies_path)
                _place_new_nodes(net, before, drop_pos=self._drop_net_pos, anchor=lgt)
                lgt.setDisplayFlag(True)
                lgt.setSelected(True, clear_all_selected=True)
            return lgt

        if cat == hou.objNodeTypeCategory():
            with hou.undos.group('SoulAssetLib: Load IES Light'):
                hgt_type = 'hlight::2.0' if hou.objNodeTypeCategory().nodeType('hlight::2.0') else 'hlight'
                lgt = net.createNode(hgt_type, _safe_node_name(entry.name))
                self._apply_ies_to_light(lgt, ies_path)
                _place_new_obj_node(net, lgt, drop_pos=self._drop_net_pos)
                lgt.setSelected(True, clear_all_selected=True)
            return lgt

        self._note('Drop IES profiles in /stage (Solaris) or /obj, or onto an existing light node.')
        return None

    def _load_audio(self, entry: AssetEntry, use_absolute: bool = False):
        """Drop an audio file into CHOPs, /ch, or /obj as a File CHOP (creating
        a chopnet when needed), or update an existing File CHOP in place."""
        import hou

        audio_path = self._entry_drop_path(entry, use_absolute)
        if not audio_path:
            return None

        hit = self._drop_hit_node()
        if hit is not None:
            try:
                if (hit.type().category() == hou.chopNodeTypeCategory()
                        and hit.type().name() == 'file'):
                    with hou.undos.group('SoulAssetLib: Update File CHOP'):
                        parm = hit.parm('file')
                        if parm is not None:
                            parm.set(audio_path)
                    self._set_status_msg(f'Updated audio on {hit.name()} to "{entry.name}".')
                    return hit
            except Exception:
                pass

        net = _network_editor_pwd()
        if net is None or net.path() == '/':
            net = hou.node('/obj')
        if net is None:
            return None

        cat = net.childTypeCategory()
        if cat == hou.chopNodeTypeCategory():
            with hou.undos.group('SoulAssetLib: Load Audio CHOP'):
                before = set(net.children())
                fchop = net.createNode('file', _safe_node_name(entry.name))
                parm = fchop.parm('file')
                if parm is not None:
                    parm.set(audio_path)
                _place_new_nodes(net, before, drop_pos=self._drop_net_pos, anchor=fchop)
                if not before:
                    fchop.setDisplayFlag(True)
                    fchop.setAudioFlag(True)
                fchop.setSelected(True, clear_all_selected=True)
            return fchop

        is_obj = (cat == hou.objNodeTypeCategory())
        is_ch = (net.path() == '/ch' or cat == hou.chopNetNodeTypeCategory())
        if is_obj or is_ch:
            with hou.undos.group('SoulAssetLib: Load Audio'):
                before = set(net.children())
                cnet = net.createNode('chopnet', _safe_node_name(entry.name))
                if is_obj:
                    _place_new_obj_node(net, cnet, drop_pos=self._drop_net_pos)
                else:
                    _place_new_nodes(net, before, drop_pos=self._drop_net_pos, anchor=cnet)
                fchop = cnet.createNode('file', _safe_node_name(entry.name))
                parm = fchop.parm('file')
                if parm is not None:
                    parm.set(audio_path)
                fchop.setDisplayFlag(True)
                fchop.setAudioFlag(True)
                cnet.setSelected(True, clear_all_selected=True)
            return fchop

        self._note('Drop audio assets in a CHOP network, /ch, or /obj, or onto an existing File CHOP.')
        return None

    def _load_opencl(self, entry: AssetEntry, use_absolute: bool = False):
        """Drop an OpenCL (``.cl``) file into a Copernicus COP network as an
        ``opencl`` COP with parms, signatures, and bindings auto-configured, or
        update an existing ``opencl`` COP when dropped directly onto it."""
        import hou

        raw_path = (entry.metadata or {}).get('file', '')
        if not raw_path:
            return None
        code = _read_opencl_source(raw_path)
        if not code:
            self._note(f'Could not read OpenCL file: {raw_path}')
            return None

        hit = self._drop_hit_node()
        if hit is not None:
            try:
                htype = hit.type()
                if htype.category().name() == 'Cop' and htype.name() == 'opencl':
                    with hou.undos.group('SoulAssetLib: Update OpenCL COP'):
                        configure_cop_opencl_node(hit, raw_path, code=code)
                    self._set_status_msg(f'Updated OpenCL on {hit.name()} to "{entry.name}".')
                    return hit
            except Exception:
                pass
            try:
                if hit.childTypeCategory().name() == 'Cop':
                    with hou.undos.group('SoulAssetLib: Load OpenCL COP'):
                        node = hit.createNode('opencl', _safe_node_name(entry.name))
                        configure_cop_opencl_node(node, raw_path, code=code)
                        node.setSelected(True, clear_all_selected=True)
                    return node
            except Exception:
                pass

        net = _network_editor_pwd()
        if net is None:
            self._note('Drop OpenCL (.cl) assets inside a Copernicus COP network (copnet).')
            return None

        try:
            cat_name = net.childTypeCategory().name()
        except Exception:
            cat_name = ''

        if cat_name == 'Cop':
            with hou.undos.group('SoulAssetLib: Load OpenCL COP'):
                before = set(net.children())
                node = net.createNode('opencl', _safe_node_name(entry.name))
                configure_cop_opencl_node(node, raw_path, code=code)
                _place_new_nodes(net, before, drop_pos=self._drop_net_pos, anchor=node)
                node.setSelected(True, clear_all_selected=True)
            return node

        if cat_name == 'CopNet':
            with hou.undos.group('SoulAssetLib: Load OpenCL COP'):
                before = set(net.children())
                copnet = net.createNode('copnet', _safe_node_name(entry.name))
                _place_new_nodes(net, before, drop_pos=self._drop_net_pos, anchor=copnet)
                node = copnet.createNode('opencl', _safe_node_name(entry.name))
                configure_cop_opencl_node(node, raw_path, code=code)
                copnet.setSelected(True, clear_all_selected=True)
            return node

        self._note('Drop OpenCL (.cl) assets inside a Copernicus COP network (copnet).')
        return None

    def load_material_only(self, entry: AssetEntry, renderer_name: str,
                           use_absolute: bool = False):
        """Build only the renderer material from *entry*'s textures, skipping
        any geometry import. Usable for plants and models whose `get_asset_files`
        returns a PBR channel dict (basecolor, normal, etc.).
        """
        use_absolute = self._library_use_absolute(entry, use_absolute)
        if self._ensure_cached(entry) is False:
            return
        self._advance_entry_drop_pos()
        self._load_material(entry, renderer_name, use_absolute=use_absolute)

    # ------------------------------------------------------------------
    # Palette loaders
    # ------------------------------------------------------------------

    _PALETTE_EXPORT_LABELS = [
        'Color SOP  (one node per color)',
        'VEX Ramp',
        'Karma Ramp',
    ]

    # Maps type-name prefix → (ramp_token, is_octane)
    _PALETTE_RAMP_NODES = {
        'kma_rampconst':            ('vramp',            False),
    }

    # The name each renderer ramp is created with, so a palette dropped onto one
    # can refresh a stale palette name without touching a hand-named node.
    _PALETTE_RAMP_PREFIX = {
        'kma_rampconst':            'karma_ramp_',
    }

    # A palette dropped into a LOP stage holds its ramp inside a material builder
    # in a materiallibrary — the same route a PBR material takes, never a stray
    # matnet in /obj. Karma has no dedicated USD builder; its material is a
    # material-flagged subnet.
    _PALETTE_LOP_BUILDERS = {
        2: 'subnet',
    }

    # Checked before a LOP builder exists: the container is an HDA that loads even
    # without the renderer's compiled plugin, so a container-only check would leave
    # half-built material behind when the ramp or shader type is missing.
    _PALETTE_REQUIRED_TYPES = {
        2: ('kma_rampconst', 'mtlxstandard_surface'),
    }
    # The registered renderer each palette choice builds for, so a LOP drop can
    # connect its ramp through that renderer's own base-colour wiring.
    _PALETTE_CHOICE_RENDERERS = {
        2: 'Karma',
    }

    @classmethod
    def _ramp_parm_for(cls, node):
        """Return (token, is_octane) for a supported ramp holder, else None."""
        typename = node.type().name()
        for pat, (token, is_oct) in cls._PALETTE_RAMP_NODES.items():
            if typename == pat or typename.startswith(pat):
                return (token, is_oct)
        if typename == 'attribwrangle':
            for parm in node.parms():
                tmpl = parm.parmTemplate()
                if isinstance(tmpl, hou.RampParmTemplate) and tmpl.parmType() == hou.rampParmType.Color:
                    return (parm.name(), False)
        if cls._is_color_sop(node):
            mode = node.parm('colortype')
            if mode is not None and mode.eval() == 3 and node.parm('ramp') is not None:   # 3 = Ramp from Attribute
                return ('ramp', False)
        # Copernicus Ramp. The category guard is load-bearing: several node types
        # are called 'ramp'.
        if typename == 'ramp' and node.type().category() == hou.copNodeTypeCategory():
            return ('ramp', False)
        return None

    @staticmethod
    def _is_color_sop(node) -> bool:
        ntype = node.type()
        return ntype.nameComponents()[2] == 'color' and ntype.category() == hou.sopNodeTypeCategory()

    @staticmethod
    def _visible_ramp_keys(ramp):
        """(pos, value) in position order, minus zero-width end keys: a key stacked
        under another at the ramp start (the later one shows) or end (the earlier
        one shows) never appears in the gradient, so it is not part of the palette."""
        keys = sorted(zip(ramp.keys(), ramp.values()), key=lambda kv: kv[0])
        if not keys:
            return []
        lo, hi = keys[0][0], keys[-1][0]
        if lo == hi:
            return keys[-1:]
        start = max(i for i, (pos, _) in enumerate(keys) if pos == lo)
        end = min(i for i, (pos, _) in enumerate(keys) if pos == hi)
        return keys[start:end + 1]

    @classmethod
    def palette_from_nodes(cls, nodes):
        """[(name, '#RRGGBB')] when every node is a Color SOP or a supported ramp holder, else None.

        Ramp keys become swatches in position order (positions are dropped; the
        loader re-spaces evenly). Colors go ACEScg → sRGB hex, the inverse of the
        loader; Octane gradients are linear sRGB so they skip the OCIO leg."""
        from .ase_parser import acescg_to_hex, linear_srgb_to_hex
        out = []
        for node in nodes:
            if cls._is_color_sop(node):
                color = node.parmTuple('color')
                mode = node.parm('colortype')
                if color is not None and (mode is None or mode.eval() == 0):   # 0 = Constant; Ramp from Attribute falls through to the ramp path
                    out.append((node.name(), acescg_to_hex(color.eval())))
                    continue
            hit = cls._ramp_parm_for(node)
            if hit is None:
                return None
            # A mono COP ramp hides its RGB ramp — saving those keys would not be
            # the ramp the user is looking at.
            if node.type().category() == hou.copNodeTypeCategory():
                sig = node.parm('signature')
                if sig is not None and sig.evalAsString() != 'f3':
                    return None
            token, is_oct = hit
            parm = node.parm(token)
            if parm is None:
                return None
            ramp = parm.evalAsRamp()
            if not ramp.isColor():
                return None
            convert = linear_srgb_to_hex if is_oct else acescg_to_hex
            keys = cls._visible_ramp_keys(ramp)
            out.extend((f'{node.name()}_{i:02d}', convert(val)) for i, (_, val) in enumerate(keys, 1))
        return out or None

    def _infer_palette_target(self):
        """Return (node, token, is_octane) if a single known ramp node is selected, else None."""
        try:
            net = _network_editor_pwd()
            sel = [n for n in net.selectedChildren() if n.isSelected()]
            if len(sel) != 1:
                return None
            hit = self._ramp_parm_for(sel[0])
            if hit is not None:
                return (sel[0],) + hit
        except Exception:
            pass
        return None

    def _write_ramp_to_node(self, node, token: str, colors,
                            interp: str = palette_interp.DEFAULT):
        """Populate an existing ramp node with evenly-spaced palette colors."""
        N = len(colors)
        if N == 0:
            return
        positions = palette_interp.positions(N, interp)
        ramp_parm = node.parm(token)
        if ramp_parm is None:
            return
        basis = palette_interp.basis_index(interp)
        ramp_parm.set(N)
        for i, (pos, col) in enumerate(zip(positions, colors), start=1):
            node.parm(f'{token}{i}pos').set(float(pos))
            node.parm(f'{token}{i}cr').set(float(col[0]))
            node.parm(f'{token}{i}cg').set(float(col[1]))
            node.parm(f'{token}{i}cb').set(float(col[2]))
            _set_parm(node, f'{token}{i}interp', basis)

    @classmethod
    def _rename_palette_ramp(cls, node, name: str):
        """Follow the palette a dropped-onto ramp now holds — a ramp keeps the
        FIRST palette's name otherwise. Only our own auto-names are refreshed,
        so a hand-named node is left alone."""
        prefix = next((pre for pat, pre in cls._PALETTE_RAMP_PREFIX.items()
                       if node.type().name() == pat
                       or node.type().name().startswith(pat)), None)
        if prefix is None or not node.name().startswith(prefix):
            return
        safe = re.sub(r'\W+', '_', name).strip('_') or 'palette'
        node.setName(prefix + safe, unique_name=True)

    @MaterialBuilder.suspend_viewport_updates
    def _create_renderer_ramp(self, name: str, choice: int, palette, convert,
                              interp: str = palette_interp.DEFAULT):
        """Create a new renderer-specific ramp node from palette colors."""
        import hou
        import re as _re
        from .hou_context import hda_type_to_create, is_lop_context, is_materiallibrary
        net = _network_editor_pwd()
        lop_builder = None
        if net.type().name() == 'matnet' or _is_material_container(net):
            matnet = net
        elif is_lop_context(net) or is_materiallibrary(net):
            vop_cat = hou.vopNodeTypeCategory()
            required = ((self._PALETTE_LOP_BUILDERS.get(choice),)
                        + self._PALETTE_REQUIRED_TYPES.get(choice, ()))
            for tname in required:
                if tname and not hda_type_to_create(vop_cat, tname):
                    raise RendererUnavailableError(
                        self._PALETTE_CHOICE_RENDERERS.get(choice, ''), tname)
            matnet = self._lop_palette_container(net, choice, name,
                                                 self._drop_pos_in_network())
            if matnet is None:
                return
            lop_builder = matnet
        elif net.childTypeCategory() in (hou.objNodeTypeCategory(), hou.sopNodeTypeCategory()):
            matnet = net.node('color_palette')
            if matnet is None or matnet.type().name() != 'matnet':
                matnet = net.createNode('matnet', 'color_palette')
                with contextlib.suppress(Exception):
                    matnet.moveToGoodPosition()
        else:
            obj_net = hou.node('/obj')
            matnet = obj_net.node('color_palette')
            if matnet is None or matnet.type().name() != 'matnet':
                matnet = obj_net.createNode('matnet', 'color_palette')
                with contextlib.suppress(Exception):
                    matnet.moveToGoodPosition()

        safe = _re.sub(r'\W+', '_', name).strip('_') or 'palette'
        N = len(palette)

        from .ase_parser import hex_to_acescg, hex_to_linear_srgb

        before = list(matnet.children())
        colors = [convert(h) for _, h in palette]
        node = matnet.createNode('kma_rampconst')
        node.setName(f'karma_ramp_{safe}', unique_name=True)
        self._write_ramp_to_node(node, 'vramp', colors, interp)

        if lop_builder is not None:
            renderer = self._builders.get(self._PALETTE_CHOICE_RENDERERS.get(choice))
            shader = None
            if renderer is not None:
                with contextlib.suppress(Exception):
                    shader = renderer.connect_base_color(lop_builder, node)
            if shader is not None:
                # Anchored to the shader the builder's definition placed. Never
                # layoutChildren() here — it drags a network we did not author.
                with contextlib.suppress(Exception):
                    anchor = shader.position()
                    node.setPosition(hou.Vector2(anchor.x() - 2.0, anchor.y()))
        else:
            _place_new_nodes(matnet, before, self._drop_pos_in_network() if matnet is net else None,
                             anchor=node, layout=True)
        hou.ui.setStatusMessage(
            f'Created {node.name()} with {N} colors.',
            severity=hou.severityType.Message)

    def _lop_palette_container(self, lop_ctx, choice: int, name: str, drop_pos=None):
        """Where a palette's ramp belongs in a LOP stage: inside a material builder
        in a materiallibrary, the same route a PBR material takes — never a stray
        matnet in /obj. Returns None if the library could not be resolved."""
        before = list(lop_ctx.children())
        matlib = self._resolve_batch_matlib(lop_ctx)
        if matlib is None:
            return None
        if matlib.parent() == lop_ctx and matlib not in before:
            _place_new_nodes(lop_ctx, before, drop_pos, anchor=matlib, layout=True)
        builder_type = self._PALETTE_LOP_BUILDERS.get(choice)
        if builder_type is None:
            return matlib
        safe = re.sub(r'\W+', '_', name).strip('_') or 'palette'
        before_in_lib = list(matlib.children())
        builder = matlib.createNode(builder_type, f'palette_{safe}')
        if builder_type == 'subnet':
            # A plain subnet is not a Karma material. It needs the material flag
            # AND the MaterialX Builder parms — without `tabmenumask` the Tab menu
            # inside it is empty and the USD MaterialX translator ignores it.
            from .renderers.karma import apply_mtlx_builder_parms
            with contextlib.suppress(Exception):
                builder.setMaterialFlag(True)
            apply_mtlx_builder_parms(builder, karma=True)
        _place_new_nodes(matlib, before_in_lib, layout=True)
        # A library that already lists its materials authors nothing for a builder
        # it was never told about.
        self._register_lop_material(matlib, builder)
        return builder

    @staticmethod
    def _lop_sopcreate(lop_ctx, drop_pos=None):
        """The SOP network a palette's Color SOPs / VEX ramp belong in: inside the
        selected SOP Create, else a new one placed at the drop. None if it cannot
        be made.

        A SOP Create's own children are LOPs — its editable SOP network is
        ``sopnet/create``, and creating a SOP on the node itself raises
        "Cannot create a node inside a locked asset".
        """
        import hou
        try:
            selected = [n for n in hou.selectedNodes()
                        if n.parent() == lop_ctx
                        and n.type().name().startswith('sopcreate')]
        except Exception:
            selected = []
        if selected:
            created = selected[0]
        else:
            before = list(lop_ctx.children())
            try:
                created = lop_ctx.createNode('sopcreate', 'palette_sopcreate')
            except Exception:
                hou.ui.displayMessage(
                    'Could not create a SOP Create here. Drop one into the stage and try again.')
                return None
            _place_new_nodes(lop_ctx, before, drop_pos, anchor=created, layout=True)
        return created.node('sopnet/create')

    @MaterialBuilder.suspend_viewport_updates
    def _create_cop_ramp(self, net, name: str, palette,
                         interp: str = palette_interp.DEFAULT):
        """A palette dropped into a COP network is a Ramp COP — the only thing it
        could build here, which is why the load dialog is skipped."""
        import hou
        from .ase_parser import hex_to_acescg
        safe = re.sub(r'\W+', '_', name).strip('_') or 'palette'
        before = list(net.children())
        node = net.createNode('ramp')
        node.setName(f'palette_ramp_{safe}', unique_name=True)
        _set_parm(node, 'signature', 'f3')   # RGB, not the mono ramp
        # Copernicus is linear-first and one-to-one with SOP attributes, so its
        # values live in the working space — the conversion the VEX and Color SOP
        # paths already use. The Write/ROP applies the output conversion.
        self._write_ramp_to_node(node, 'ramp', [hex_to_acescg(h) for _, h in palette], interp)
        _place_new_nodes(net, before, self._drop_pos_in_network(), anchor=node, layout=True)
        hou.ui.setStatusMessage(
            f'Created {node.name()} with {len(palette)} colors.',
            severity=hou.severityType.Message)

    _PALETTE_CHOICE_FOR_CONTEXT = {'karma': 2}   # index into _PALETTE_EXPORT_LABELS

    def _load_palette(self, entry: AssetEntry, renderer_name: str = ''):
        """Load a palette entry as Color SOPs or a color ramp."""
        from .ase_parser import load_palette_file, hex_to_acescg, hex_to_linear_srgb, hex_to_srgb_float
        from .hou_context import is_lop_context
        import hou
        import re as _re

        palette = load_palette_file(entry.metadata.get('file', ''))
        if not palette:
            hou.ui.displayMessage(f'No colors found in "{entry.name}".')
            return
        interp = entry.metadata.get('palette_interp', palette_interp.DEFAULT)
        if interp not in palette_interp.VALUES:
            interp = palette_interp.DEFAULT

        # Auto-detect a selected ramp node — no dialog needed
        target = self._infer_palette_target()
        if target is not None:
            node, token, is_oct = target
            _conv = hex_to_linear_srgb if is_oct else hex_to_acescg
            colors = [_conv(h) for _, h in palette]
            with hou.undos.group('SoulAssetLib: Apply Palette to Ramp'):
                if node.type().category() == hou.copNodeTypeCategory():
                    # A COP ramp has two ramps; a colour palette needs the RGB one
                    # ('f3'), not rampmono.
                    _set_parm(node, 'signature', 'f3')
                self._write_ramp_to_node(node, token, colors, interp)
                self._rename_palette_ramp(node, entry.name)
            hou.ui.setStatusMessage(
                f'Applied {len(palette)} colors from "{entry.name}" to {node.name()}.',
                severity=hou.severityType.Message)
            return

        net = _network_editor_pwd()

        # A COP network has nothing to choose between: a palette can only become a
        # Ramp COP here, so skip the dialog entirely.
        if net.childTypeCategory() == hou.copNodeTypeCategory():
            with hou.undos.group('SoulAssetLib: Export Palette'):
                self._create_cop_ramp(net, entry.name, palette, interp)
            return

        auto_choice = (self._PALETTE_CHOICE_FOR_CONTEXT.get(_detect_matnet_context(net, renderer_name))
                       if _is_material_container(net) else None)
        if auto_choice is not None:   # inside a material builder the renderer is already decided
            choice = auto_choice
        elif self._in_batch and self._palette_export_mode is not None:
            choice = self._palette_export_mode
        else:
            result = hou.ui.selectFromList(
                self._PALETTE_EXPORT_LABELS,
                default_choices=[1],  # VEX Ramp default
                clear_on_cancel=True,  # else Cancel returns default_choices and reads as a pick
                exclusive=True,
                title='Load Palette',
                message=f'"{entry.name}" — {entry.metadata.get("palette_count", len(palette))} colors',
            )
            if not result:
                return
            choice = result[0]
            if self._in_batch:
                self._palette_export_mode = choice

        needs_geo_container = False
        lop_sop_target = False
        if choice in (0, 1) and net.childTypeCategory() != hou.sopNodeTypeCategory():
            if net.childTypeCategory() == hou.objNodeTypeCategory():
                needs_geo_container = True
            elif is_lop_context(net):
                lop_sop_target = True
            else:
                hou.ui.displayMessage('Switch to a SOP geometry network first.')
                return

        drop_pos = self._drop_pos_in_network()
        with hou.undos.group('SoulAssetLib: Export Palette'):
            if needs_geo_container:   # inside the group so one undo removes it too
                safe_name = _re.sub(r'\W+', '_', entry.name).strip('_') or 'palette'
                before_obj = list(net.children())
                geo = net.createNode('geo', safe_name, run_init_scripts=False)
                _place_new_nodes(net, before_obj, drop_pos, anchor=geo, layout=True)
                net = geo
                drop_pos = None   # the drop was in the OBJ net; inside the new geo just lay out
            elif lop_sop_target:   # inside the group so one undo removes it too
                net = self._lop_sopcreate(net, drop_pos)
                if net is None:
                    return
                drop_pos = None   # the drop was in the stage; inside the SOP Create just lay out
            before = list(net.children())
            if choice == 0:  # Color SOP
                for name, hexval in palette:
                    safe = _re.sub(r'\W+', '_', name).strip('_') or 'color'
                    n = net.createNode('color', f'color_{safe}')
                    n.parmTuple('color').set(hex_to_acescg(hexval))
                    n.setColor(hou.Color(*hex_to_srgb_float(hexval)))
                _place_new_nodes(net, before, drop_pos, layout=True)
                hou.ui.setStatusMessage(
                    f'Created {len(palette)} Color SOPs from "{entry.name}".',
                    severity=hou.severityType.Message)

            elif choice == 1:  # VEX Ramp
                colors = [hex_to_acescg(h) for _, h in palette]
                N = len(colors)
                positions = palette_interp.positions(N, interp)
                wr = net.createNode('attribwrangle')
                wr.setName('ramp_from_palette', unique_name=True)
                wr.parm('class').set(2)  # point wrangle
                ptg = wr.parmTemplateGroup()
                ptg.append(hou.RampParmTemplate(
                    'palette_ramp', 'Palette Ramp', hou.rampParmType.Color))
                wr.setParmTemplateGroup(ptg)
                wr.parm('palette_ramp').set(N)
                for i, (pos, col) in enumerate(zip(positions, colors), start=1):
                    wr.parm(f'palette_ramp{i}pos').set(float(pos))
                    wr.parm(f'palette_ramp{i}cr').set(float(col[0]))
                    wr.parm(f'palette_ramp{i}cg').set(float(col[1]))
                    wr.parm(f'palette_ramp{i}cb').set(float(col[2]))
                    _set_parm(wr, f'palette_ramp{i}interp',
                              palette_interp.basis_index(interp))
                wr.parm('snippet').set(
                    'float u = f@__colorattrib;\n'
                    "v@Cd = chramp('palette_ramp', u);\n")
                _place_new_nodes(net, before, drop_pos, anchor=wr, layout=True)
                hou.ui.setStatusMessage(
                    f'Created {wr.name()} with {N} keys from "{entry.name}".',
                    severity=hou.severityType.Message)

            elif choice == 2:
                self._create_renderer_ramp(entry.name, choice, palette, hex_to_acescg, interp)

    # ------------------------------------------------------------------
    # Private loaders
    # ------------------------------------------------------------------

    def _load_node_tree(self, entry: AssetEntry):
        with hou.undos.group('SoulAssetLib: Import Node Tree'):
            return self._load_node_tree_impl(entry)

    def _load_node_tree_impl(self, entry: AssetEntry):
        from . import node_serializer
        from .hou_context import is_lop_context, is_materiallibrary, is_obj_context, is_sop_context
        target = _network_editor_pwd()
        drop_pos = self._drop_pos_in_network()

        if entry.metadata.get('hda_library'):
            from .hda_assets import load
            loaded_hda = load(entry.metadata['file'], target, drop_pos)
            _stamp_and_apply_preset(entry, loaded_hda)
            return loaded_hda
        nt_meta = entry.metadata.get('node_tree_meta', {})
        if nt_meta.get('soul_format') == 'soul-native-material-network-v1':
            from soul_pipeline.material_networks import load
            try:
                loaded_net = load(entry.metadata['file'], target, drop_pos)
                _stamp_and_apply_preset(entry, loaded_net)
                return loaded_net
            except Exception as exc:
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                    hou.ui.displayMessage(f"Material network cannot be loaded in this context:\n\n{exc}",
                                          severity=hou.severityType.Warning, title="Context Mismatch")
                return None

        preset_data = nt_meta.get('preset_data')
        file_path = entry.metadata.get('file', '')
        if not preset_data and file_path and os.path.isfile(file_path):
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    candidate = json.load(f)
                    if isinstance(candidate, dict) and candidate.get('soul_format') == 'soul-material-parameter-preset-v1':
                        preset_data = candidate
            except Exception:
                pass

        if nt_meta.get('is_material_preset') or preset_data:
            from soul_pipeline import material_presets
            if not preset_data and file_path:
                try:
                    preset_data = json.loads(Path(file_path).read_text(encoding='utf-8'))
                except Exception as exc:
                    hou.ui.displayMessage(f'Failed to read preset file:\n{exc}', severity=hou.severityType.Error)
                    return None

            # Find target node under cursor or selected
            target_node = getattr(self, '_drop_light_target', None)
            if target_node is None:
                pane = _active_network_editor()
                if pane is not None:
                    try:
                        target_node = _network_node_at_cursor(pane, pane.cursorPosition(False))
                    except Exception:
                        pass
            if target_node is None:
                sel = [n for n in hou.selectedNodes() if n.parent() == target]
                if len(sel) == 1:
                    target_node = sel[0]
            if target_node is None and target is not None and target != hou.node('/'):
                target_node = target

            if target_node is None:
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                    hou.ui.displayMessage(
                        'Cannot apply preset: no target node found under cursor or selected.\n\n'
                        'Drag directly over a node or select a node in the network editor first.',
                        severity=hou.severityType.Warning,
                        title="Context Warning"
                    )
                return None

            try:
                ready, skipped = material_presets.plan(target_node, preset_data)
                if not ready:
                    reason = '; '.join(f'{n}: {r}' for n, r in skipped) if skipped else 'No matching parameters.'
                    raise ValueError(f"Parameters do not match node '{target_node.name()}' ({target_node.type().name()}).\n{reason}")
                material_presets.apply(target_node, preset_data)
                hou.ui.setStatusMessage(
                    f"Applied preset '{preset_data.get('name', entry.name)}' to {target_node.name()}.",
                    severity=hou.severityType.Message
                )
                return target_node
            except Exception as exc:
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                    hou.ui.displayMessage(
                        f"Cannot apply preset '{entry.name}':\n\n{exc}",
                        severity=hou.severityType.Warning,
                        title="Context Mismatch"
                    )
                return None
        is_mat_tree = bool(nt_meta.get('renderer'))
        in_vopnet      = False
        sel_replace    = False
        _replaced_old_pos = None
        _replaced       = None
        _replaced_name  = ''
        _replaced_path  = ''
        _replaced_aside = ''
        _replaced_deps  = ()
        _replaced_lop_refs = ((), (), ())
        _replaced_outputs = ()
        _first          = True
        geo_targets = self._material_assign_obj_targets() if is_mat_tree else []
        if is_mat_tree and target is not None:
            in_vopnet = _is_material_container(target)
            if not in_vopnet:
                _first = self._sel_replace_queue is None
                _sel = self._next_replace_target(target)
                if _sel is not None:
                    sel_replace     = True
                    _replaced_old_pos = _sel.position()
                    _replaced       = _sel
                    _replaced_name  = _sel.name()
                    _replaced_path  = _sel.path()
                    _replaced_deps  = self._external_dependents(_sel)
                    _replaced_outputs = self._capture_material_outputs(_sel)
                    _replaced_lop_refs = self._capture_lop_material_refs(_sel, _replaced_deps)
                    try:
                        _replaced.setName(_replaced_name + '__soulassetlib_old',
                                          unique_name=True)
                    except Exception:
                        pass
                    _replaced_aside = _replaced.path()
            if in_vopnet:
                _replaced_old_pos = target.position()
                _vopnet_parent  = target.parent()
                # Rename aside and destroy only AFTER a successful load — a failed
                # deserialize must leave the existing material untouched.
                _replaced      = target
                _replaced_name = target.name()
                _replaced_path = target.path()
                _replaced_deps = self._external_dependents(target)
                _replaced_outputs = self._capture_material_outputs(target)
                _replaced_lop_refs = self._capture_lop_material_refs(target, _replaced_deps)
                with contextlib.suppress(Exception):
                    _replaced.setName(_replaced_name + '__soulassetlib_old', unique_name=True)
                _replaced_aside = _replaced.path()
                try:
                    _pane = _active_network_editor()
                    if _pane is not None:
                        _pane.cd(_vopnet_parent.path())
                except Exception:
                    pass
                target = _vopnet_parent
            elif not sel_replace:
                try:
                    if is_lop_context(target) or is_materiallibrary(target):
                        if is_lop_context(target):
                            kind, picked, _pattern, _prim = self._viewport_drop_target()
                            if kind == 'lop' and picked:
                                anchor = target.displayNode()
                                if anchor is not None:
                                    self._load_node_tree_lop_assign(
                                        entry, target, anchor, prim_pattern=picked)
                                    return
                            _lop_target = self._get_selected_lop_target(target)
                            if _lop_target is not None:
                                self._load_node_tree_lop_assign(entry, target, _lop_target)
                                return
                        matlib = resolve_lop_material_parent(target)
                        if matlib is not None:
                            target = matlib
                    elif is_obj_context(target) or is_sop_context(target):
                        existing_mat = self._obj_material_parent(geo_targets)
                        mat = (existing_mat
                               or self._resolve_mat_parent(entry.name, target)
                               or hou.node('/mat')
                               or hou.node('/').createNode('matnet', 'mat'))
                        if mat is not None:
                            if existing_mat is None and not mat.children() and drop_pos is not None:
                                with contextlib.suppress(Exception):
                                    mat.setPosition(drop_pos)
                            target = mat
                except Exception:
                    pass

        try:
            before = set(target.children()) if target is not None else set()
            container = node_serializer.load_node_tree(entry.metadata['file'], target)
            if _replaced is not None and container is not None and container != target:
                self._restore_material_outputs(container, _replaced_outputs)
                _replaced.destroy()
                _replaced = None

            if target is not None:
                try:
                    _allow = is_lop_context(target) or is_materiallibrary(target)
                except Exception:
                    _allow = False
                self._reroot_serialized_textures(
                    [c for c in target.children() if c not in before], _allow,
                    source_root_raw=self._source_library_raw(entry))

            if is_mat_tree and container is not None and container != target:
                with contextlib.suppress(Exception):
                    container.setMaterialFlag(True)

            if container == target:
                if _replaced is not None:
                    # Flat tree (loose nodes) — nothing replaces the old
                    # container; keep it and undo the rename-aside.
                    with contextlib.suppress(Exception):
                        _replaced.setName(_replaced_name)
                    _replaced = None
                new_nodes = [c for c in target.children() if c not in before]
                _stamp_and_apply_preset(entry, new_nodes)
                if is_mat_tree:
                    for n in new_nodes:
                        with contextlib.suppress(Exception):
                            n.setMaterialFlag(True)
                if target is not None and target.type().name() == 'materiallibrary':
                    for n in new_nodes:
                        self._register_lop_material(target, n)
                _place_new_nodes(target, before, drop_pos)
                if (not is_mat_tree and target is not None
                        and is_lop_context(target)):
                    # Flat non-mat LOP import: chain each recreated terminal
                    # into the stage — loose lights must reach the cooked chain.
                    for n in new_nodes:
                        if not n.outputConnections():
                            self._wire_lop_after_selected(target, n)
                if is_mat_tree and new_nodes:
                    self._navigate_to_mat(new_nodes[0], geo_targets)
                return
            if container is not None and container != target:
                _stamp_and_apply_preset(entry, container)
            if (in_vopnet or sel_replace) and container is not None and container != target:
                if _replaced_old_pos is not None:
                    container.setPosition(_replaced_old_pos)
                # Imported name wins; old assignments follow via repoint. The
                # rename-aside rewrote tracked refs, so both paths are swept.
                for _old in dict.fromkeys((_replaced_aside, _replaced_path)):
                    self._repoint_material_refs(
                        _old, container.path(), _replaced_deps)
                self._repoint_lop_material_refs(container, _replaced_lop_refs)
                if in_vopnet:
                    try:
                        _pane = _active_network_editor()
                        if _pane is not None:
                            _pane.cd(container.path())
                    except Exception:
                        pass
                    self._apply_shot_materialpath(geo_targets, container)
                else:
                    # First armed entry clears the selection, so a mixed
                    # geo+container selection assigns only the first rebuilt
                    # material to the geo; later entries add to the selection.
                    with contextlib.suppress(Exception):
                        container.setSelected(True, clear_all_selected=_first)
                    if _first:
                        self._apply_shot_materialpath(geo_targets, container)
                return
            if drop_pos is not None:
                container.setPosition(drop_pos)
            if (not is_mat_tree and container is not None and container != target
                    and target is not None and is_lop_context(target)):
                self._wire_lop_after_selected(target, container)
            if target is not None and target.type().name() == 'materiallibrary':
                self._register_lop_material(target, container)
            if is_mat_tree:
                self._apply_shot_materialpath(geo_targets, container)
            if not geo_targets:
                container.setSelected(True, clear_all_selected=True)
            self._navigate_to_mat(container, geo_targets)
        except Exception as e:
            if _replaced is not None:
                with contextlib.suppress(Exception):
                    _replaced.setName(_replaced_name)
            hou.ui.displayMessage(
                'Node tree load failed:\n{}'.format(e),
                severity=hou.severityType.Error,
            )

    def _load_node_tree_lop_assign(self, entry, net_pwd, target_node, prim_pattern=None):
        """Load a serialised node-tree material into a materiallibrary wired
        after *target_node*, then wire an assignmaterial in-line.
        """
        from . import node_serializer

        def build(matlib):
            try:
                before = set(matlib.children())
                container = node_serializer.load_node_tree(
                    entry.metadata['file'], matlib)
            except Exception as e:
                hou.ui.displayMessage(
                    'Node tree load failed:\n{}'.format(e),
                    severity=hou.severityType.Error,
                )
                return None
            self._reroot_serialized_textures(
                [c for c in matlib.children() if c not in before], True,
                source_root_raw=self._source_library_raw(entry))
            if container is matlib:
                new_nodes = [c for c in matlib.children() if c not in before]
                _stamp_and_apply_preset(entry, new_nodes)
                return new_nodes[0].name() if new_nodes else None
            if container is not None:
                _stamp_and_apply_preset(entry, container)
            return container.name() if container is not None else None

        self._lop_assign_material(entry, net_pwd, target_node, build, prim_pattern=prim_pattern)

    @staticmethod
    def _wire_lop_after_selected(net_pwd, node):
        """Chain a stage-authoring LOP (a light) into the cooked stage: input
        after the currently selected node in *net_pwd*, else its display node,
        rerouting the anchor's downstream through *node* and carrying its
        display/render flags over — an unwired light authors an island stage
        nothing renders."""
        try:
            anchor = next((n for n in hou.selectedNodes()
                           if n.parent() == net_pwd), None)
            if anchor is None:
                anchor = net_pwd.displayNode()
            if anchor is not None and anchor.type().name() == 'output':
                # a subnet's own output stub is never a sensible anchor — the
                # light would dead-end past the subnet's exit
                anchor = None
            adopted = False
            if anchor is None:
                # No selected and no display node — no display flag exists
                # anywhere in this network, so nothing cooks at all. A
                # subnet's wired output stub is the exit: insert between the
                # stub's input and the stub so the light reaches the cooked
                # stage. Otherwise adopt the unique output-less child (an
                # unflagged chain end); with no unambiguous chain, self-flag
                # (the model drops' convention) — an unwired, unflagged light
                # authors an invisible island stage.
                stub = next((c for c in net_pwd.children()
                             if c != node and c.type().name() == 'output'
                             and c.input(0) is not None
                             and c.input(0) != node), None)
                ends = [c for c in net_pwd.children()
                        if c != node and not c.outputConnections()
                        # a LOP subnet's own output stub child is never a
                        # chain end to chain after
                        and c.type().name() != 'output']
                if stub is not None:
                    anchor = stub.input(0)
                    adopted = True
                elif len(ends) == 1:
                    anchor = ends[0]
                    adopted = True
                else:
                    node.setDisplayFlag(True)
                    node.setGenericFlag(hou.nodeFlag.Render, True)
                    return
            if anchor == node:
                return
            pre_conns = [(c.outputNode(), c.inputIndex())
                         for c in anchor.outputConnections()
                         # only the main stage output reroutes — a secondary
                         # output (e.g. a Split LOP's second branch) isn't the
                         # light's to replace and stays on the anchor
                         if c.outputIndex() == 0]
            node.setInput(0, anchor)
            for out_node, input_idx in pre_conns:
                with contextlib.suppress(Exception):
                    out_node.setInput(input_idx, node)
            if adopted or anchor.isDisplayFlagSet():
                node.setDisplayFlag(True)
            # the LOP render flag is a generic flag — LopNode has no
            # isRenderFlagSet/setRenderFlag
            if adopted or anchor.isGenericFlagSet(hou.nodeFlag.Render):
                node.setGenericFlag(hou.nodeFlag.Render, True)
        except Exception:
            pass

    def _lop_assign_material(self, entry, net_pwd, target_node, build_mat, prim_pattern=None):
        """Shared materiallibrary + assignmaterial wiring after *target_node*.
        *build_mat(matlib)* creates the material inside the library and returns
        its name, or None to abort before the assignmaterial tail. *prim_pattern*,
        when given (a viewport-picked USD prim path), is used verbatim instead of
        being derived from *target_node*'s own primpath parm."""
        safe_name = _safe_node_name(entry.name)

        with hou.undos.group('SoulAssetLib: Assign Material'):
            matlib = None
            if self._in_batch and self._lop_material_parent is not None:
                try:
                    _ = self._lop_material_parent.path()
                    if self._lop_material_parent.parent() == net_pwd:
                        matlib = self._lop_material_parent
                except Exception:
                    self._lop_material_parent = None
            if matlib is None:
                # An explicitly selected materiallibrary is a stronger signal
                # of intent than whichever one happens to already be wired
                # after target_node — mirrors resolve_lop_material_parent.
                try:
                    selected = [n for n in hou.selectedNodes()
                                if n.parent() == net_pwd
                                and n.type().name() == 'materiallibrary']
                    if len(selected) == 1:
                        matlib = selected[0]
                except Exception:
                    pass
            assign = None
            if (target_node.type().name() == 'assignmaterial'
                    and target_node.userData('soulassetlib_drop') == '1'):
                # repeated viewport drops anchor on the previous drop's assign — reuse its pair
                inp = target_node.input(0)
                if inp is not None and inp.type().name() == 'materiallibrary':
                    assign = target_node
                    if matlib is None:
                        matlib = inp
            if matlib is None:
                for out in target_node.outputs():
                    if out.type().name() == 'materiallibrary':
                        matlib = out
                        break

            def _feeds(src, dst):
                try:
                    return any(c.outputNode() == dst for c in src.outputConnections())
                except Exception:
                    return False

            pre_conns = []
            if matlib is None:
                pre_conns = [
                    (c.outputNode(), c.inputIndex())
                    for c in target_node.outputConnections()
                ]
                matlib = net_pwd.createNode('materiallibrary',
                                            safe_name + '_materials')
                matlib.setInput(0, target_node)
                matlib.setPosition(target_node.position() + hou.Vector2(0, -1.5))
                matlib_in_chain = True
            else:
                matlib_in_chain = _feeds(target_node, matlib)
            if self._in_batch:
                self._lop_material_parent = matlib

            mat_prefix = '/materials/'
            p = matlib.parm('matpathprefix')
            if p is not None:
                mat_prefix = p.evalAsString()

            mat_name = build_mat(matlib)
            if mat_name is None:
                return
            mat_node = matlib.node(mat_name)
            if mat_node is not None:
                self._register_lop_material(matlib, mat_node)

            # A materiallibrary picked up via explicit selection (or a batch
            # cache shared across unrelated targets) may not sit anywhere in
            # target_node's own live chain — e.g. a shared library used only
            # by path elsewhere. The assignmaterial doing the BINDING must
            # stay in target_node's chain regardless of where the material
            # itself was built, or the binding never reaches the final
            # composed stage and the picked prim pattern can't resolve.
            if assign is not None:
                assign_input_node = matlib
            else:
                if matlib_in_chain:
                    assign_search_node = matlib
                    assign_input_node = matlib
                else:
                    assign_search_node = target_node
                    assign_input_node = target_node
                    if not pre_conns:
                        pre_conns = [
                            (c.outputNode(), c.inputIndex())
                            for c in target_node.outputConnections()
                        ]

                for out in assign_search_node.outputs():
                    if out.type().name() == 'assignmaterial':
                        assign = out
                        break
                if assign is None:
                    assign = net_pwd.createNode('assignmaterial',
                                                safe_name + '_assign')
                    assign.setUserData('soulassetlib_drop', '1')
                    assign.setInput(0, assign_input_node)
                    assign.setPosition(assign_input_node.position() + hou.Vector2(0, -1.5))
                    for out_node, input_idx in pre_conns:
                        with contextlib.suppress(Exception):
                            out_node.setInput(input_idx, assign)

            if prim_pattern:
                geo_pattern = prim_pattern
            else:
                root = self._prim_path_from_node(target_node)
                # root + '/**' matches descendants only — a leaf prim (e.g. a
                # primitive Sphere LOP with no children) then matches nothing.
                geo_pattern = '/**' if root == '/' else root + ' ' + root + '/**'
            mat_path = self._resolve_composed_mat_path(assign_input_node, mat_prefix, mat_name)

            if prim_pattern:
                self._reconcile_assign_slots(assign, prim_pattern)
            num_parm = assign.parm('nummaterials')
            idx = (num_parm.eval() if num_parm is not None else 0) + 1
            if num_parm is not None:
                num_parm.set(idx)
            p = assign.parm('primpattern{}'.format(idx))
            if p is not None:
                p.set(geo_pattern)
            p = assign.parm('matspecpath{}'.format(idx))
            if p is not None:
                p.set(mat_path)
            if prim_pattern:
                # scan the assign's OWN stage — earlier drops' bindings live in
                # this node's other slots, invisible on the input stage
                strong, purposes = self._bind_spec(
                    assign, prim_pattern,
                    getattr(self, '_drop_whole_object', False))
                if strong:
                    p = assign.parm('bindstrength{}'.format(idx))
                    if p is not None:
                        p.set('strong')
                for purpose in purposes:
                    if num_parm is None:
                        break
                    idx += 1
                    num_parm.set(idx)
                    for pname, val in (('primpattern', geo_pattern),
                                       ('matspecpath', mat_path),
                                       ('bindstrength', 'strong' if strong else 'fallback'),
                                       ('bindpurpose', purpose)):
                        p = assign.parm('{}{}'.format(pname, idx))
                        if p is not None:
                            p.set(val)

            assign.setDisplayFlag(True)
            if prim_pattern and mat_node is not None:
                self._drop_status(mat_node, prim_pattern, net_pwd.path())

    @staticmethod
    def _should_thin_wall(entry: AssetEntry, texture_files: dict) -> bool:
        """Plant-shaped geometry and atlases with translucency render more
        correctly (and much faster — no SSS) with thin_walled=1 — generic
        across libraries; packed ORT carries translucency in its B channel."""
        if entry.asset_type != 'atlas' and not entry.uses_plant_geo():
            return False
        tf = texture_files or {}
        return 'translucency' in tf or 'roughness_ort' in tf

    @staticmethod
    def _get_selected_lop_target(net_pwd):
        """Return the first node selected inside net_pwd that can receive a
        material assignment, else None.

        Structural check, not a node-type allowlist: a node qualifies if it
        has a resolvable primpath-shaped parm (``_prim_path_from_node``) AND
        its own output stage actually contains a prim there. This stays
        correct across SideFX renaming/adding LOP primitive types (H22
        alone renamed two: Layout LOP -> Paint Instances LOP, Instancer LOP
        -> Copy to Points LOP) without needing a maintained type list.
        """
        try:
            for node in hou.selectedNodes():
                if node.parent() != net_pwd:
                    continue
                root = AssetLoader._prim_path_from_node(node)
                if root == '/':
                    continue
                try:
                    if node.stage().GetPrimAtPath(root).IsValid():
                        return node
                except Exception:
                    continue
        except Exception:
            pass
        return None

    @staticmethod
    def _rel_bind_purpose(rel_name):
        """Purpose token of a material-binding relationship name, direct
        (material:binding:full) or collection-based
        (material:binding:collection:full:<name>); None for all-purpose."""
        parts = rel_name.split(':')
        if len(parts) == 3 and parts[2] in ('full', 'preview'):
            return parts[2]
        if len(parts) >= 5 and parts[2] == 'collection' and parts[3] in ('full', 'preview'):
            return parts[3]
        return None

    @staticmethod
    def _bind_spec(stage_node, prim_path, whole):
        """(strong, purposes) for a viewport-picked target. Strong for instance
        roots and whole-object gestures over bound descendants — a component
        pick on an unclaimed face must not override sibling subset materials.
        Purposes (full/preview) bound on, below, or above the target need
        mirroring purposed slots: USD resolves a purposed binding before any
        all-purpose one, regardless of strength."""
        try:
            from pxr import Usd
            prim = stage_node.stage().GetPrimAtPath(prim_path)
            if not prim:
                return False, ()
            purposes = set()
            desc_bound = False
            on_target = True
            for d in Usd.PrimRange(prim, Usd.TraverseInstanceProxies()):
                for rel in d.GetAuthoredRelationships():
                    name = rel.GetName()
                    if not name.startswith('material:binding') or not rel.GetTargets():
                        continue
                    if not on_target:
                        desc_bound = True
                    purpose = AssetLoader._rel_bind_purpose(name)
                    if purpose:
                        purposes.add(purpose)
                on_target = False
            anc = prim.GetParent()
            while anc and str(anc.GetPath()) != '/':
                for rel in anc.GetAuthoredRelationships():
                    name = rel.GetName()
                    if name.startswith('material:binding') and rel.GetTargets():
                        purpose = AssetLoader._rel_bind_purpose(name)
                        if purpose:
                            purposes.add(purpose)
                anc = anc.GetParent()
            strong = prim.IsInstance() or (whole and desc_bound)
            return strong, tuple(sorted(purposes))
        except Exception:
            return False, ()

    @staticmethod
    def _reconcile_assign_slots(assign, prim_pattern):
        """Latest gesture wins inside a reused assign: remove slots the new
        target supersedes (same prim or beneath it), demote strong ancestor
        slots that would otherwise shadow the new binding. Only touches nodes
        this loader created (soulassetlib_drop stamp) — never a user's own assign."""
        try:
            if assign.userData('soulassetlib_drop') != '1':
                return
            num_parm = assign.parm('nummaterials')
            if num_parm is None:
                return
            i = 1
            while i <= num_parm.eval():
                p = assign.parm('primpattern{}'.format(i))
                pat = p.evalAsString() if p is not None else ''
                # multi-token/glob patterns are non-viewport slots — leave them alone
                if not pat or ' ' in pat or '*' in pat:
                    i += 1
                    continue
                if pat == prim_pattern or pat.startswith(prim_pattern + '/'):
                    before = num_parm.eval()
                    num_parm.removeMultiParmInstance(i - 1)
                    if num_parm.eval() >= before:  # locked/channel-driven multiparm
                        i += 1
                    continue
                if prim_pattern.startswith(pat + '/'):
                    sp = assign.parm('bindstrength{}'.format(i))
                    if sp is not None and sp.evalAsString() == 'strong':
                        sp.set('fallback')
                i += 1
        except Exception:
            pass

    @staticmethod
    def _resolve_composed_mat_path(input_node, mat_prefix, mat_name):
        """Where a just-built material actually lives on *input_node*'s own
        composed stage — NOT necessarily ``mat_prefix + mat_name``.

        A materiallibrary's ``matpathprefix`` is only correct as seen from
        its own output; a downstream ``graftbranches``/reference can re-root
        ``/materials/...`` under an arbitrary parent (e.g.
        ``/shot/geometry/materials/materials/...``) before it reaches the
        node an assignmaterial actually binds against. Search for the prim
        by name instead of trusting the prefix survived the graft.
        """
        fallback = '{}{}'.format(mat_prefix, mat_name)
        try:
            stage = input_node.stage()
        except Exception:
            return fallback
        prefix_leaf = mat_prefix.strip('/').split('/')[-1] if mat_prefix.strip('/') else ''
        suffix = '/{}/{}'.format(prefix_leaf, mat_name) if prefix_leaf else '/' + mat_name
        name_match = None
        try:
            for prim in stage.Traverse():
                if prim.GetName() != mat_name:
                    continue
                path = str(prim.GetPath())
                if path.endswith(suffix):
                    return path
                # ponytail: first same-named prim if the suffix never matches
                # (e.g. a graft that also renames the leaf scope) — could bind
                # the wrong material if an unrelated one shares the name
                # elsewhere on the stage; upgrade if that's ever seen for real.
                if name_match is None:
                    name_match = path
        except Exception:
            pass
        return name_match or fallback

    @staticmethod
    def _prim_path_from_node(node):
        """Read USD prim root from node parms; fall back to '/'."""
        for pname in ('primpath', 'primpath1', 'referenceprimpath'):
            parm = node.parm(pname)
            if parm is not None:
                val = parm.eval().strip()
                if val and val != '/':
                    return val
        return '/'

    def _load_material(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False):
        library = entry.library
        if library is None:
            hou.ui.displayMessage(
                'Cannot load material: no library attached to this entry.',
                severity=hou.severityType.Warning,
            )
            return
        texture_files = library.get_asset_files(entry) or {}
        if not texture_channels(texture_files):
            self._note('{}: no texture set found — untextured material'.format(entry.name))
        ctx = _network_editor_pwd()

        # Check if dropped onto an existing shader subnet / node with texture parameters
        target_node = getattr(self, '_drop_light_target', None)
        if target_node is None:
            pane = _active_network_editor()
            if pane is not None:
                for for_drop in (False, True):
                    try:
                        pos = pane.cursorPosition(for_drop)
                        target_node = _network_node_at_cursor(pane, pos)
                        if target_node is not None:
                            break
                    except Exception:
                        pass

        if target_node is not None and texture_files:
            mat_maps = [(ch, ch, path) for ch, path in texture_files.items() if ch != 'file' and not str(ch).startswith('dep_')]
            choice = self._prompt_pbr_map_choice(entry, mat_maps, return_is_all=True)
            if not choice:
                return target_node
            chosen_maps, is_all = choice
            if not chosen_maps:
                return target_node
            if self._apply_pbr_to_shader_node(target_node, entry, chosen_maps, use_absolute=use_absolute, is_all=is_all):
                return target_node
        is_lop = False
        try:
            if ctx is not None:
                is_lop = (
                    ctx.type().name() == 'materiallibrary'
                    or ctx.childTypeCategory() == hou.lopNodeTypeCategory()
                    or (ctx.parent() is not None
                        and ctx.parent().type().name() == 'materiallibrary')
                )
        except Exception:
            is_lop = False
        if is_lop:
            renderer_name = self._lop_material_renderer(renderer_name)
        builder = self._get_builder(renderer_name)
        if builder is None:
            return
        if not use_absolute:
            texture_files = {k: self._relativize(v, allow_spaces=is_lop)
                             for k, v in texture_files.items()}
        params = _entry_build_params(entry)
        params.setdefault('bump_mode', self._bump_mode)
        params.setdefault('material_type', self._material_type)
        params.setdefault('uv_mode', entry.metadata.get('uv_mode', self._uv_mode))
        params.setdefault('import_scale', 0.01)
        if self._should_thin_wall(entry, texture_files):
            params.setdefault('standard_surface', {})['thin_walled'] = 1
        if (is_lop and ctx is not None
                and ctx.childTypeCategory() == hou.lopNodeTypeCategory()):
            # An armed Shift replace wins over the pick/selected-target assign
            # routes — the node-tree loader checks replace first; falling
            # through reaches the shared replace block below. A queue that
            # exists at all (spent or not) also skips the routes: spent means
            # later batch entries import as new, never bind the pick.
            replace_route = False
            if self._replace_selected:
                if self._sel_replace_queue is None:
                    replace_route = bool(self._selected_material_containers(ctx))
                else:
                    replace_route = True
            if not replace_route:
                kind, picked, _pattern, _prim = self._viewport_drop_target()
                if kind == 'lop' and picked:
                    anchor = ctx.displayNode()
                    if anchor is not None:
                        self._load_material_lop_assign(
                            entry, ctx, anchor, builder, texture_files, params,
                            prim_pattern=picked)
                        return
                _target = self._get_selected_lop_target(ctx)
                if _target is not None:
                    self._load_material_lop_assign(
                        entry, ctx, _target, builder, texture_files, params)
                    return
        # In-vopnet rebuild: if the NE is inside a renderer material container
        # (SOP vopnet or LOP material builder), replace its contents in-place.
        in_vopnet = ctx is not None and _is_material_container(ctx)
        if in_vopnet:
            with hou.undos.group('SoulAssetLib: Rebuild Material'):
                mat_node = self._rebuild_existing_vopnet(
                    ctx, entry, builder, texture_files, params)
                if mat_node is not None:
                    try:
                        _pane = _active_network_editor()
                        if _pane is not None:
                            _pane.cd(mat_node.path())
                    except Exception:
                        pass
            return

        first = self._sel_replace_queue is None
        sel_target = self._next_replace_target(ctx)
        # Gathered before the replace mutates the selection — a mixed
        # geo+container selection assigns the first rebuilt material to the geo.
        geo_targets = self._material_assign_obj_targets()
        if sel_target is not None:
            with hou.undos.group('Replace selected material'):
                mat = self._rebuild_existing_vopnet(
                    sel_target, entry, builder, texture_files, params)
                if mat is not None:
                    with contextlib.suppress(Exception):
                        mat.setSelected(True, clear_all_selected=first)
                    if first:
                        self._apply_shot_materialpath(geo_targets, mat)
            return

        # Placement invariant: position whichever node becomes a new direct child of ctx (material, fresh matnet, or batch matlib) at the drop, exactly once; a reused matlib adds no new child and stays put.
        before_ctx = set(ctx.children()) if ctx is not None else set()
        with hou.undos.group('SoulAssetLib: Import Material'):
            # Batch-cache a single materiallibrary when dropping multiple materials
            # into a LOP context.
            parent = None
            if self._in_batch and is_lop and renderer_name in ('Karma', 'MaterialX'):
                parent = self._resolve_batch_matlib(ctx)
            elif not is_lop:
                parent = (self._obj_material_parent(geo_targets)
                          or self._resolve_mat_parent(entry.name, ctx))
            mat_node = builder.build_material(entry.name, texture_files, params, parent=parent)
            if mat_node is not None:
                _stamp_and_apply_preset(entry, mat_node)
            if is_lop and mat_node is not None:
                self._register_lop_material(mat_node.parent(), mat_node)
            _place_new_nodes(ctx, before_ctx, self._drop_pos_in_network())
            self._apply_shot_materialpath(geo_targets, mat_node)
            self._navigate_to_mat(mat_node, geo_targets)

    def _prompt_pbr_map_choice(self, entry: AssetEntry, maps: list, return_is_all: bool = False):
        """Open a themed popup menu at the cursor location allowing the user to pick
        which map from *maps* ([(ch, label, path), ...]) to import, or 'All'.
        Returns the list of chosen (ch, label, path) tuples, or (list, bool) if return_is_all=True.
        """
        if not maps:
            return ([], False) if return_is_all else []
        override = (entry.metadata or {}).get('_pbr_map_choice')
        if override is not None:
            choice_str = str(override).strip().lower()
            if choice_str in ('all', '*'):
                return (list(maps), True) if return_is_all else list(maps)
            if choice_str in ('', 'cancel', 'none'):
                return ([], False) if return_is_all else []
            picked = [m for m in maps if m[0].lower() == choice_str or m[1].lower() == choice_str]
            return (picked, False) if return_is_all else picked

        if not hou.isUIAvailable():
            return (list(maps), True) if return_is_all else list(maps)

        try:
            try:
                from PySide6.QtWidgets import QMenu
                from PySide6.QtGui import QCursor
                from PySide6.QtCore import QPoint
            except ImportError:
                from PySide2.QtWidgets import QMenu
                from PySide2.QtGui import QCursor
                from PySide2.QtCore import QPoint
            from .theme import theme

            parent_win = None
            with contextlib.suppress(Exception):
                parent_win = hou.qt.mainWindow()
            menu = QMenu(parent_win)
            menu.setStyleSheet(theme.popup_menu_style())

            action_map = {}
            for ch, label, path in maps:
                act = menu.addAction(label)
                action_map[act] = ([(ch, label, path)], False)
            menu.addSeparator()
            all_act = menu.addAction('All')
            action_map[all_act] = (list(maps), True)

            if self._drop_screen_pos is not None:
                pos = QPoint(int(self._drop_screen_pos[0]), int(self._drop_screen_pos[1]))
            else:
                pos = QCursor.pos()

            chosen = menu.exec(pos) if _PYSIDE6_AL else menu.exec_(pos)
            res = action_map.get(chosen, ([], False))
            if return_is_all:
                return res
            return res[0]
        except Exception:
            return (list(maps), True) if return_is_all else list(maps)

    _PBR_SHADER_NODE_OPTIONS = [
        ('mtlximage', 'MaterialX Image', 'mtlx'),
        (None, None, 'separator'),
        ('kma_hextiled_texture', 'Karma Hex Tiled', 'karma'),
        ('kma_hextiled_triplanar', 'Karma Hex Tiled Triplanar', 'karma'),
    ]

    def _prompt_pbr_node_type(self, entry: AssetEntry) -> str:
        """Prompt user for texture node type to create in a shader network.
        Returns one of ('mtlximage', 'kma_hextiled_texture', 'kma_hextiled_triplanar'),
        or '' if cancelled.
        """
        override = (entry.metadata or {}).get('_pbr_node_type')
        if override:
            val = str(override).strip().lower()
            if val in ('cancel', 'none', 'abort'):
                return ''
            for ntype, label, group in self._PBR_SHADER_NODE_OPTIONS:
                if ntype and (val == ntype or val == label.lower() or val in label.lower()):
                    return ntype
            return val

        if not hou.isUIAvailable():
            return 'mtlximage'

        try:
            try:
                from PySide6.QtWidgets import QMenu
                from PySide6.QtGui import QCursor
                from PySide6.QtCore import QPoint
            except ImportError:
                from PySide2.QtWidgets import QMenu
                from PySide2.QtGui import QCursor
                from PySide2.QtCore import QPoint
            from .theme import theme

            parent_win = None
            with contextlib.suppress(Exception):
                parent_win = hou.qt.mainWindow()
            menu = QMenu(parent_win)
            menu.setStyleSheet(theme.popup_menu_style())

            action_map = {}
            for ntype, label, group in self._PBR_SHADER_NODE_OPTIONS:
                if group == 'separator':
                    menu.addSeparator()
                elif ntype and label:
                    act = menu.addAction(label)
                    action_map[act] = ntype

            pos = QCursor.pos()
            chosen = menu.exec(pos) if _PYSIDE6_AL else menu.exec_(pos)
            return action_map.get(chosen, '')
        except Exception:
            return 'mtlximage'

    def _find_texture_parms_on_node(self, node) -> Dict[str, Any]:
        """Find parameters on node that correspond to PBR texture channels."""
        if node is None or not hasattr(node, 'parms'):
            return {}

        found: Dict[str, Tuple[int, Any]] = {}  # channel -> (score, parm)

        for parm in node.parms():
            pname = parm.name().lower()
            if pname in ('tabmenumask', 'tabsubtopics', 'keywords', 'shop_materialpath'):
                continue
            try:
                pt = parm.parmTemplate()
                if hasattr(pt, 'dataType'):
                    dt = pt.dataType()
                    dt_name = getattr(dt, 'name', lambda: str(dt))() if callable(getattr(dt, 'name', None)) else str(dt)
                    if 'string' not in str(dt_name).lower():
                        continue
            except Exception:
                if hasattr(parm, 'eval') and not isinstance(parm.eval(), str):
                    continue

            pname = parm.name().lower()
            plabel = ''
            with contextlib.suppress(Exception):
                plabel = parm.description().lower()

            match_info = _match_parm_to_pbr_channel(pname, plabel)
            if match_info:
                ch, score = match_info
                # Higher score wins if multiple parms match same channel
                if ch not in found or score > found[ch][0]:
                    found[ch] = (score, parm)

        return {ch: item[1] for ch, item in found.items()}

    def _find_parm_toggle(self, node, tex_parm_name: str) -> Optional[Any]:
        """Find any enable/use toggle associated with a texture parameter on node."""
        if node is None or not hasattr(node, 'parm'):
            return None
        low = tex_parm_name.lower()
        bases = [low]
        prefixes = (
            'map_', 'tex_', 'file_', 'filepath_', 'path_', 'image_', 'img_',
            'mat_', 'pbr_', 'in_', 'input_', 'shader_', 'parm_',
        )
        suffixes = ('_map', '_texture', '_tex', '_file', '_filepath', '_path', '_image', '_img')
        for prefix in prefixes:
            if low.startswith(prefix) and len(low) > len(prefix):
                bases.append(low[len(prefix):])
        for b in list(bases):
            for suffix in suffixes:
                if b.endswith(suffix) and len(b) > len(suffix):
                    bases.append(b[:-len(suffix)])
        candidates = []
        seen = set()
        for idx, base in enumerate(bases):
            patterns = [
                f'use_{base}', f'enable_{base}', f'{base}_use', f'{base}_enable',
                f'{base}_on', f'has_{base}',
            ]
            if idx > 0:
                patterns.extend([
                    f'use_{base}_map', f'enable_{base}_map',
                    f'use_{base}_texture', f'enable_{base}_texture',
                ])
            for c in patterns:
                if c not in seen:
                    seen.add(c)
                    candidates.append(c)
        for c in candidates:
            p = node.parm(c)
            if p is not None:
                try:
                    pt = p.parmTemplate()
                    if hasattr(pt, 'dataType'):
                        dt = pt.dataType()
                        dt_name = getattr(dt, 'name', lambda: str(dt))() if callable(getattr(dt, 'name', None)) else str(dt)
                        if any(t in str(dt_name).lower() for t in ('int', 'toggle')):
                            return p
                    pd = getattr(sys.modules.get('hou'), 'parmData', getattr(hou, 'parmData', None))
                    toggle_types = tuple(getattr(pd, name) for name in ('Int', 'Toggle') if hasattr(pd, name))
                    if toggle_types and pt.dataType() in toggle_types:
                        return p
                except Exception:
                    return p
        return None

    def _apply_pbr_to_shader_node(self, target_node, entry: AssetEntry,
                                  maps: List[Tuple[str, str, str]], use_absolute: bool = False,
                                  is_all: bool = False) -> bool:
        """Replace parameters of an uber shader subnet / shader node with PBR texture map paths.

        If is_all is True:
          - Sets the texture path and enables toggle (1) for all incoming maps.
          - For any recognized texture channel on the shader missing from incoming maps,
            clears the parameter ("") and disables toggle (0) so it falls back to constant.
        If is_all is False:
          - Only modifies the specifically selected map(s) and enables their toggle(s).
        """
        if target_node is None or not maps:
            return False

        parm_map = self._find_texture_parms_on_node(target_node)
        effective_target = target_node

        # If target_node is a subnetwork with no matching top-level texture parms, check immediate children
        if not parm_map and hasattr(target_node, 'isSubNetwork') and target_node.isSubNetwork():
            with contextlib.suppress(Exception):
                for child in target_node.children():
                    cp = self._find_texture_parms_on_node(child)
                    if len(cp) >= 2 or (len(cp) == 1 and ('basecolor' in cp or 'diffuse' in cp)):
                        parm_map = cp
                        effective_target = child
                        break
                if not parm_map:
                    child_parm_map = {}
                    for child in target_node.children():
                        c_name = child.name().lower()
                        c_type = child.type().name().lower()
                        if 'image' in c_type or 'texture' in c_type or 'triplanar' in c_type:
                            fparm = child.parm('file') or child.parm('filename')
                            if fparm is not None:
                                m = _match_parm_to_pbr_channel(c_name)
                                if m:
                                    child_parm_map[m[0]] = fparm
                    if child_parm_map:
                        parm_map = child_parm_map

        if not parm_map:
            return False

        is_lop = False
        with contextlib.suppress(Exception):
            is_lop = (
                effective_target.type().name() == 'materiallibrary'
                or (effective_target.parent() is not None and effective_target.parent().type().name() == 'materiallibrary')
            )
        is_cop = False
        with contextlib.suppress(Exception):
            is_cop = _is_cop_network(effective_target) or _is_cop_network(effective_target.parent())

        # Build mapping of incoming channels to paths
        incoming_by_channel = {}
        for ch, _label, raw_path in maps:
            canon_ch = _canonical_pbr_channel(ch)
            incoming_by_channel[canon_ch] = raw_path

        updated = []
        undos_group = getattr(getattr(hou, 'undos', None), 'group', None)
        ctx_mgr = undos_group(f'SoulAssetLib: Apply Textures to {effective_target.name()}') if undos_group else contextlib.nullcontext()
        with ctx_mgr:
            is_subnet = hasattr(effective_target, 'isSubNetwork') and effective_target.isSubNetwork()
            # Store parm names to avoid stale hou.Parm pointers if Houdini rebuilds subnet parms
            parm_name_map = {ch: parm.name() for ch, parm in parm_map.items()}

            if is_all:
                for ch_key, target_parm_name in parm_name_map.items():
                    target_parm = effective_target.parm(target_parm_name)
                    if target_parm is None:
                        continue
                    raw_path = incoming_by_channel.get(ch_key)
                    if raw_path is None and ch_key == 'basecolor':
                        raw_path = incoming_by_channel.get('diffuse') or incoming_by_channel.get('albedo')
                    elif raw_path is None and ch_key in ('ambient_occlusion', 'ao'):
                        raw_path = incoming_by_channel.get('ao') or incoming_by_channel.get('ambient_occlusion')
                    elif raw_path is None and ch_key == 'arm':
                        raw_path = incoming_by_channel.get('orm') or incoming_by_channel.get('rma') or incoming_by_channel.get('mr')
                    elif raw_path is None and ch_key in ('metallic', 'metalness'):
                        raw_path = incoming_by_channel.get('metallic') or incoming_by_channel.get('metalness')
                    elif raw_path is None and ch_key in ('displacement', 'disp', 'height'):
                        raw_path = incoming_by_channel.get('displacement') or incoming_by_channel.get('disp') or incoming_by_channel.get('height')

                    toggle = self._find_parm_toggle(effective_target, target_parm.name())

                    if raw_path:
                        resolved = raw_path if use_absolute else self._relativize(raw_path, allow_spaces=(is_lop or is_cop))
                        try:
                            target_parm.deleteAllKeyframes()
                        except Exception:
                            pass
                        target_parm.set(resolved)
                        if toggle is not None:
                            try:
                                toggle.set(1)
                            except Exception:
                                pass

                        if is_subnet:
                            with contextlib.suppress(Exception):
                                for child in effective_target.children():
                                    if child.type().name() in ('parameter', 'subnetconnector'):
                                        pn = child.parm('parmname')
                                        if pn and pn.eval() == target_parm.name():
                                            fdef = child.parm('filedef')
                                            if fdef is not None:
                                                fdef.set(resolved)
                                        elif toggle is not None and pn and pn.eval() == toggle.name():
                                            tdef = child.parm('toggledef')
                                            if tdef is not None:
                                                tdef.set(1)
                        updated.append((target_parm.name(), ch_key))
                    else:
                        # Missing: empty field and disable toggle
                        try:
                            target_parm.deleteAllKeyframes()
                        except Exception:
                            pass
                        target_parm.set('')
                        if toggle is not None:
                            try:
                                toggle.set(0)
                            except Exception:
                                pass

                        if is_subnet:
                            with contextlib.suppress(Exception):
                                for child in effective_target.children():
                                    if child.type().name() in ('parameter', 'subnetconnector'):
                                        pn = child.parm('parmname')
                                        if pn and pn.eval() == target_parm.name():
                                            fdef = child.parm('filedef')
                                            if fdef is not None:
                                                fdef.set('')
                                        elif toggle is not None and pn and pn.eval() == toggle.name():
                                            tdef = child.parm('toggledef')
                                            if tdef is not None:
                                                tdef.set(0)
                        updated.append((target_parm.name(), f'{ch_key} (cleared)'))
            else:
                for ch, _label, raw_path in maps:
                    canon_ch = _canonical_pbr_channel(ch)
                    target_parm_name = parm_name_map.get(canon_ch)
                    if target_parm_name is None and canon_ch == 'basecolor':
                        target_parm_name = parm_name_map.get('diffuse') or parm_name_map.get('albedo')
                    elif target_parm_name is None and canon_ch in ('ambient_occlusion', 'ao'):
                        target_parm_name = parm_name_map.get('ao') or parm_name_map.get('ambient_occlusion')
                    elif target_parm_name is None and canon_ch == 'arm':
                        target_parm_name = parm_name_map.get('orm') or parm_name_map.get('rma') or parm_name_map.get('mr')
                    elif target_parm_name is None and canon_ch in ('metallic', 'metalness'):
                        target_parm_name = parm_name_map.get('metallic') or parm_name_map.get('metalness')
                    elif target_parm_name is None and canon_ch in ('displacement', 'disp', 'height'):
                        target_parm_name = parm_name_map.get('displacement') or parm_name_map.get('disp') or parm_name_map.get('height')

                    target_parm = effective_target.parm(target_parm_name) if target_parm_name else None
                    if target_parm is not None:
                        resolved = raw_path if use_absolute else self._relativize(raw_path, allow_spaces=(is_lop or is_cop))
                        try:
                            target_parm.deleteAllKeyframes()
                        except Exception:
                            pass
                        target_parm.set(resolved)
                        updated.append((target_parm.name(), canon_ch))

                        toggle = self._find_parm_toggle(effective_target, target_parm.name())
                        if toggle is not None:
                            try:
                                toggle.set(1)
                            except Exception:
                                pass

                        if is_subnet:
                            with contextlib.suppress(Exception):
                                for child in effective_target.children():
                                    if child.type().name() in ('parameter', 'subnetconnector'):
                                        pn = child.parm('parmname')
                                        if pn and pn.eval() == target_parm.name():
                                            fdef = child.parm('filedef')
                                            if fdef is not None:
                                                fdef.set(resolved)
                                        elif toggle is not None and pn and pn.eval() == toggle.name():
                                            tdef = child.parm('toggledef')
                                            if tdef is not None:
                                                tdef.set(1)

        if updated:
            with contextlib.suppress(Exception):
                effective_target.setSelected(True, clear_all_selected=True)
            msg = f"Updated {effective_target.name()} with {len(updated)} texture map(s) from '{entry.name}'."
            with contextlib.suppress(Exception):
                hou.ui.setStatusMessage(msg, hou.severityType.Message)
            return True

        return False

    def _load_pbr(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False):
        """Import a PBR texture set.

        - In a COP network: opens a themed popup menu at the cursor to pick one map
          or All, and creates ``file`` COP node(s).
        - In a Shader / VOP network: opens a themed popup menu to pick map(s), followed
          by a 2nd menu to pick node type (mtlx Image, Tiled Image, Hex Tiled, or Karma
          Hex Tiled / Triplanar).
        - Otherwise (LOP stage, OBJ, SOP, or Viewport): builds a full Karma material.
        """
        if (entry.metadata or {}).get('_force_material'):
            self._load_material(entry, renderer_name, use_absolute=use_absolute)
            return

        from .libraries.user import ordered_pbr_maps
        maps = ordered_pbr_maps(entry)
        pwd = _network_editor_pwd()

        # Check if dropped onto an existing shader subnet / node with texture parameters
        target_node = getattr(self, '_drop_light_target', None)
        if target_node is None:
            pane = _active_network_editor()
            if pane is not None:
                for for_drop in (False, True):
                    try:
                        pos = pane.cursorPosition(for_drop)
                        target_node = _network_node_at_cursor(pane, pos)
                        if target_node is not None:
                            break
                    except Exception:
                        pass

        # In COP networks, dropping onto an existing `file` COP node overrides its file
        # parameter directly, while dropping onto an HDA / subnet with PBR map parms
        # populates matching `map_*` / `use_*` parameters (clearing missing maps when All).
        if not self._drop_is_viewport and _is_cop_network(pwd):
            if not maps:
                return
            is_plain_file_cop = False
            if target_node is not None:
                with contextlib.suppress(Exception):
                    is_plain_file_cop = (target_node.type().name() == 'file')
            has_pbr_target = False
            if target_node is not None and not is_plain_file_cop:
                pbr_parms = self._find_texture_parms_on_node(target_node)
                is_multi_pbr = len(pbr_parms) >= 2 or (
                    len(pbr_parms) == 1
                    and next(iter(pbr_parms.values())).name().lower() not in ('file', 'filename', 'filename1', 'map')
                )
                is_subnet = hasattr(target_node, 'isSubNetwork') and target_node.isSubNetwork()
                has_pbr_target = is_multi_pbr or is_subnet
            cop_file_parm = None
            if target_node is not None and not has_pbr_target and hasattr(target_node, 'parm'):
                for pname in ('filename', 'file', 'filename1', 'map'):
                    p = target_node.parm(pname)
                    if p is not None:
                        cop_file_parm = p
                        break
            if not hou.isUIAvailable() and '_pbr_map_choice' not in (entry.metadata or {}):
                chosen_maps, is_all = list(maps), True
            else:
                choice = self._prompt_pbr_map_choice(entry, maps, return_is_all=True)
                if not choice:
                    return target_node if target_node is not None else None
                if isinstance(choice, tuple) and len(choice) == 2:
                    chosen_maps, is_all = choice
                else:
                    chosen_maps, is_all = list(choice), False
            if not chosen_maps:
                return target_node if target_node is not None else None
            if has_pbr_target and target_node is not None:
                if self._apply_pbr_to_shader_node(target_node, entry, chosen_maps, use_absolute=use_absolute, is_all=is_all):
                    return target_node
            if cop_file_parm is not None:
                with hou.undos.group('SoulAssetLib: Update COP File Map'):
                    _ch0, _lbl0, raw_path0 = chosen_maps[0]
                    resolved0 = raw_path0 if use_absolute else self._relativize(raw_path0, allow_spaces=True)
                    cop_file_parm.set(resolved0)
                    if target_node.parm('singleimage') is not None:
                        with contextlib.suppress(Exception):
                            target_node.parm('singleimage').set(1)
                    _configure_cop_file_node(target_node, channel=_ch0, file_path=raw_path0)
                if len(chosen_maps) == 1:
                    return target_node
                chosen_maps = chosen_maps[1:]

            safe_base = _safe_node_name(entry.name)
            base_pos = self._drop_pos_in_network()
            if base_pos is None:
                try:
                    pane = _active_network_editor()
                    if pane is not None:
                        c = pane.visibleBounds().center()
                        base_pos = hou.Vector2(c[0], c[1])
                except Exception:
                    base_pos = None

            with hou.undos.group('SoulAssetLib: Import PBR to COP'):
                cop_net = pwd
                with contextlib.suppress(Exception):
                    if cop_net.childTypeCategory().name() == 'CopNet':
                        cop_net = cop_net.createNode('copnet', safe_base)
                        if base_pos is not None:
                            cop_net.setPosition(base_pos)
                        base_pos = None
                cur_y = float(base_pos[1]) if base_pos is not None else 0.0
                for ch, _label, raw_path in chosen_maps:
                    resolved = raw_path if use_absolute else self._relativize(raw_path, allow_spaces=True)
                    node_name = '{}_{}'.format(safe_base, _safe_node_name(ch))
                    node = cop_net.createNode('file', node_name)
                    for pname in ('filename', 'file', 'filename1'):
                        p = node.parm(pname)
                        if p is not None:
                            p.set(resolved)
                            break
                    if node.parm('singleimage') is not None:
                        with contextlib.suppress(Exception):
                            node.parm('singleimage').set(1)
                    _configure_cop_file_node(node, channel=ch, file_path=raw_path)
                    with contextlib.suppress(Exception):
                        node.setName(node_name, unique_name=True)
                    if base_pos is not None:
                        with contextlib.suppress(Exception):
                            node.setPosition(hou.Vector2(base_pos[0], cur_y))
                            h = 1.8
                            try:
                                h = max(float(node.size().y()), 1.8)
                            except Exception:
                                h = 1.8
                            cur_y -= (h + 1.2)
                    else:
                        with contextlib.suppress(Exception):
                            node.moveToGoodPosition()
            return target_node

        if target_node is not None and maps:
            if not hou.isUIAvailable() and '_pbr_map_choice' not in (entry.metadata or {}):
                chosen_maps, is_all = list(maps), True
            else:
                choice = self._prompt_pbr_map_choice(entry, maps, return_is_all=True)
                if not choice:
                    return target_node
                if isinstance(choice, tuple) and len(choice) == 2:
                    chosen_maps, is_all = choice
                else:
                    chosen_maps, is_all = list(choice), False
            if not chosen_maps:
                return target_node
            if self._apply_pbr_to_shader_node(target_node, entry, chosen_maps, use_absolute=use_absolute, is_all=is_all):
                return target_node

        if target_node is None and (self._drop_is_viewport or (not _is_cop_network(pwd) and not _is_mat_network(pwd) and not _is_shader_network(pwd))):
            if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                hou.ui.displayMessage(
                    'PBR assets can only be dropped into COP or Shader networks.',
                    severity=hou.severityType.Warning,
                )
            return

        if not self._drop_is_viewport and _is_mat_network(pwd):
            # In a MAT network (matnet or materiallibrary): import as a configured shader subnet.
            # Only prompt for image node type (mtlx or karma).
            node_type = self._prompt_pbr_node_type(entry)
            if not node_type:
                return

            library = entry.library
            texture_files = {}
            if library is not None:
                try:
                    texture_files = texture_channels(library.get_asset_files(entry))
                except Exception:
                    texture_files = {}
            if not texture_files and maps:
                texture_files = {ch: raw_path for ch, _lbl, raw_path in maps}

            builder = self._get_builder(renderer_name)
            if builder is None:
                return

            is_lop = False
            with contextlib.suppress(Exception):
                is_lop = pwd.type().name() == 'materiallibrary'

            if not use_absolute:
                texture_files = {k: self._relativize(v, allow_spaces=is_lop)
                                 for k, v in texture_files.items()}

            params = _entry_build_params(entry)
            params['tex_node_type'] = node_type
            params.setdefault('bump_mode', self._bump_mode)
            params.setdefault('material_type', self._material_type)
            params.setdefault('uv_mode', entry.metadata.get('uv_mode', self._uv_mode))

            with hou.undos.group('SoulAssetLib: Import PBR Material'):
                mat_node = builder.build_material(entry.name, texture_files, params, parent=pwd)
                if mat_node is not None:
                    _stamp_and_apply_preset(entry, mat_node)
                    if is_lop:
                        self._register_lop_material(pwd, mat_node)
                    drop_pos = self._drop_pos_in_network()
                    if drop_pos is not None:
                        with contextlib.suppress(Exception):
                            mat_node.setPosition(drop_pos)
                    else:
                        with contextlib.suppress(Exception):
                            mat_node.moveToGoodPosition()
                    with contextlib.suppress(Exception):
                        mat_node.setSelected(True, clear_all_selected=True)
            return

        if not self._drop_is_viewport and _is_shader_network(pwd):
            if not maps:
                return
            chosen_maps = self._prompt_pbr_map_choice(entry, maps)
            if not chosen_maps:
                return
            node_type = self._prompt_pbr_node_type(entry)
            if not node_type:
                return
            safe_base = _safe_node_name(entry.name)
            tex_in_lop = False
            try:
                tex_in_lop = (
                    pwd.type().name() == 'materiallibrary'
                    or (pwd.parent() is not None and pwd.parent().type().name() == 'materiallibrary')
                )
            except Exception:
                pass
            base_pos = self._drop_pos_in_network()
            if base_pos is None:
                try:
                    pane = _active_network_editor()
                    if pane is not None:
                        c = pane.visibleBounds().center()
                        base_pos = hou.Vector2(c[0], c[1])
                except Exception:
                    base_pos = None

            with hou.undos.group('SoulAssetLib: Import PBR Maps'):
                cur_y = float(base_pos[1]) if base_pos is not None else 0.0
                for ch, _label, raw_path in chosen_maps:
                    resolved = raw_path if use_absolute else self._relativize(raw_path, allow_spaces=tex_in_lop)
                    is_data = _is_data_channel(ch.lower(), raw_path)
                    node_name = '{}_{}'.format(safe_base, _safe_node_name(ch))
                    tex_node = pwd.createNode(node_type, node_name)
                    self._set_tex_file(tex_node, 'karma', resolved, is_data, channel=ch)
                    if node_type.startswith('kma_') and is_normal_channel(ch, raw_path):
                        p_sig = tex_node.parm('signature')
                        if p_sig is not None:
                            p_sig.set('normals')
                    with contextlib.suppress(Exception):
                        tex_node.setName(node_name, unique_name=True)
                    if base_pos is not None:
                        with contextlib.suppress(Exception):
                            tex_node.setPosition(hou.Vector2(base_pos[0], cur_y))
                            h = 2.2
                            try:
                                h = max(float(tex_node.size().y()), 2.2)
                            except Exception:
                                h = 2.2
                            cur_y -= (h + 1.2)
                    else:
                        with contextlib.suppress(Exception):
                            tex_node.moveToGoodPosition()
                    if node_type == 'mtlximage' and is_normal_channel(ch, raw_path):
                        _attach_mtlx_normalmap(pwd, tex_node)
            return

    @staticmethod
    def _external_dependents(node):
        """Nodes outside *node* that reference it (or anything inside it),
        collected BEFORE a destroy so their parms can be repointed after."""
        deps = set()
        try:
            root = node.path() + '/'
            for n in (node,) + tuple(node.allSubChildren()):
                for d in n.dependents():
                    p = d.path()
                    if p != node.path() and not p.startswith(root):
                        deps.add(d)
        except Exception:
            pass
        return deps

    @staticmethod
    def _capture_lop_material_refs(node, dependents):
        matlibs = {n for n in dependents if n.type().name() == 'materiallibrary'}
        if node.parent().type().name() == 'materiallibrary':
            matlibs.add(node.parent())
        selectors, assignments = [], []
        bindings = AssetLoader._capture_generated_material_bindings(node, matlibs)
        if not matlibs:
            return selectors, assignments, bindings
        for matlib in matlibs:
            if not matlib.isEditableInsideLockedHDA():
                continue
            for parm in matlib.parms():
                if (re.fullmatch(r'matnode\d+', parm.name())
                        and not parm.keyframes() and not parm.isLocked()
                        and matlib.node(parm.evalAsString()) == node):
                    raw = parm.unexpandedString()
                    if raw == parm.evalAsString():
                        selectors.append((parm, raw))
        matlib_sources = set(matlibs)
        for matlib in matlibs:
            parent = matlib.parent()
            while parent is not None and parent.childTypeCategory() == hou.lopNodeTypeCategory():
                matlib_sources.add(parent)
                parent = parent.parent()
        # ponytail: scan assignments per replacement; index them if large scenes make this slow.
        for assign in hou.node('/').allSubChildren():
            if (assign.type().name() != 'assignmaterial'
                    or not assign.isEditableInsideLockedHDA()):
                continue
            source = assign.input(0)
            if source is None:
                continue
            # Native subnet ancestry follows its display branch, so also match enclosing networks.
            if (not matlib_sources.intersection((source,) + source.inputAncestors())
                    and not matlibs.intersection(source.inputAncestors(follow_subnets=True))):
                continue
            output_index = assign.inputConnections()[0].outputIndex()
            for i in range(1, assign.parm('nummaterials').evalAsInt() + 1):
                parm = assign.parm(f'matspecpath{i}')
                if (assign.parm(f'matspecmethod{i}').evalAsInt() != 0
                        or parm.keyframes() or parm.isLocked()):
                    continue
                raw = parm.unexpandedString()
                if not raw.startswith('/') or raw != parm.evalAsString():
                    continue
                stage = source.stage(output_index=output_index)
                prim = stage.GetPrimAtPath(raw) if stage else None
                if prim and node.sessionId() in (prim.GetCustomDataByKey('HoudiniPrimEditorNodes') or ()):
                    assignments.append((parm, raw, source, output_index))
        return selectors, assignments, bindings

    @staticmethod
    def _repoint_lop_material_refs(node, refs):
        from . import usd_baker
        selectors, assignments, bindings = refs
        for parm, raw in selectors:
            parm.set(node.path() if raw.startswith('/') else parm.node().relativePathTo(node))
        paths_by_source = {}
        for parm, old_path, source, output_index in assignments:
            if parm.unexpandedString() != old_path:
                continue
            source_output = (source, output_index)
            if source_output not in paths_by_source:
                paths_by_source[source_output] = [
                    str(prim.GetPath()) for prim in source.stage(output_index=output_index).Traverse()
                    if prim.GetTypeName() == 'Material' and node.sessionId() in
                    (prim.GetCustomDataByKey('HoudiniPrimEditorNodes') or ())]
            paths = paths_by_source[source_output]
            if old_path in paths:
                continue
            siblings = [path for path in paths
                        if path.rsplit('/', 1)[0] == old_path.rsplit('/', 1)[0]]
            candidates = siblings or paths
            if len(candidates) == 1:
                parm.set(candidates[0])

        for parm, snippet, attrib, mapping, partitions, matlib, old_paths, settings in bindings:
            if parm.unexpandedString() != snippet:
                continue
            stage = matlib.stage()
            if stage is None:
                continue
            paths = [str(prim.GetPath()) for prim in stage.Traverse()
                     if prim.GetTypeName() == 'Material' and node.sessionId() in
                     (prim.GetCustomDataByKey('HoudiniPrimEditorNodes') or ())]
            updates = {}
            for old_path in old_paths:
                if old_path in paths:
                    continue
                siblings = [path for path in paths
                            if path.rsplit('/', 1)[0] == old_path.rsplit('/', 1)[0]]
                candidates = siblings or paths
                if len(candidates) == 1:
                    updates[old_path] = candidates[0]
            if updates:
                if settings:
                    auto, subsets, previous = settings
                    if auto.evalAsInt() != 1 or subsets.unexpandedString() != previous:
                        continue
                    # Component Geometry otherwise derives partition IDs from the new material name.
                    auto.set(0)
                    if 'materialBind' not in previous.split():
                        subsets.set((previous + ' materialBind').strip())
                parm.set(usd_baker.material_bind_vex(
                    attrib, {key: updates.get(path, path) for key, path in mapping.items()},
                    partitions))

    @staticmethod
    def _capture_generated_material_bindings(node, matlibs):
        from . import usd_baker
        bindings = []
        for matlib in matlibs:
            downstream = {matlib}
            pending = list(matlib.outputs())
            while pending:
                current = pending.pop()
                if current not in downstream:
                    downstream.add(current)
                    pending.extend(current.outputs())
            old_paths = None
            for geo in matlib.parent().children():
                if geo.type().name() not in ('sopcreate', 'componentgeometry'):
                    continue
                pending, visited = [geo], set()
                while pending:
                    current = pending.pop()
                    if current in downstream:
                        break
                    if current not in visited:
                        visited.add(current)
                        pending.extend(current.outputs())
                else:
                    continue
                if geo.type().name() == 'componentgeometry':
                    output = geo.node('sopnet/geo/default')
                else:
                    create = geo.node('sopnet/create')
                    output = create.displayNode() if create is not None else None
                if output is None:
                    continue
                for wrangle in output.inputAncestors():
                    if (wrangle.type().name() != 'attribwrangle'
                            or not re.fullmatch(r'material_bind\d*', wrangle.name())
                            or not wrangle.isEditableInsideLockedHDA()):
                        continue
                    parm = wrangle.parm('snippet')
                    if parm.keyframes() or parm.isLocked():
                        continue
                    snippet = parm.unexpandedString()
                    spec = usd_baker.material_bind_spec(snippet)
                    if spec is None or snippet != parm.evalAsString():
                        continue
                    if old_paths is None:
                        stage = matlib.stage()
                        if stage is None:
                            continue
                        old_paths = {str(prim.GetPath()) for prim in stage.Traverse()
                                     if prim.GetTypeName() == 'Material' and node.sessionId() in
                                     (prim.GetCustomDataByKey('HoudiniPrimEditorNodes') or ())}
                    attrib, mapping, partitions = spec
                    settings = ()
                    if geo.type().name() == 'componentgeometry':
                        auto = geo.parm('materialbindsubsets')
                        subsets = geo.parm('partitionattribs')
                        if auto.evalAsInt():
                            if any(p.keyframes() or p.isLocked() for p in (auto, subsets)):
                                continue
                            previous = subsets.unexpandedString()
                            if previous != subsets.evalAsString():
                                continue
                            partitions = {key: path.rsplit('/', 1)[-1]
                                          for key, path in mapping.items()}
                            settings = (auto, subsets, previous)
                    matched = old_paths.intersection(mapping.values())
                    if matched:
                        bindings.append((parm, snippet, attrib, mapping, partitions, matlib, matched, settings))
        return bindings

    @staticmethod
    def _capture_material_outputs(node):
        types = node.outputDataTypes()
        return [(connection.outputItem(), connection.inputIndex(), connection.outputIndex(),
                 types[connection.outputIndex()])
                for connection in node.outputConnections()
                if 0 <= connection.outputIndex() < len(types)]

    @staticmethod
    def _restore_material_outputs(node, connections):
        types = node.outputDataTypes()
        for target, input_index, output_index, output_type in connections:
            if output_index < len(types) and types[output_index] == output_type:
                with contextlib.suppress(hou.Error):
                    target.setInput(input_index, node, output_index)

    @staticmethod
    def _repoint_material_refs(old_path, new_path, dependents):
        """Rewrite parm references from *old_path* (or a node inside it) to
        *new_path*, so a replaced material's assignments follow the new node."""
        pre = old_path + '/'
        parms = [p for d in dependents for p in d.parms()]
        # dependents() misses unevaluated material paths, so include explicit OBJ/SOP assignments.
        try:
            seen = {d.path() for d in dependents}
            for n in hou.node('/obj').allSubChildren():
                if n.path() not in seen:
                    if n.type().category() == hou.sopNodeTypeCategory() and n.type().name() == 'material':
                        parms.extend(p for p in n.parms()
                                     if re.fullmatch(r'shop_materialpath\d+', p.name()))
                    elif n.type().category() == hou.objNodeTypeCategory():
                        sp = n.parm('shop_materialpath')
                        if sp is not None:
                            parms.append(sp)
        except Exception:
            pass
        for p in parms:
            try:
                if p.keyframes() or p.isLocked() or not p.node().isEditableInsideLockedHDA():
                    continue
                raw = p.unexpandedString()
                path = raw
                relative = not raw.startswith('/')
                if relative:
                    if not re.fullmatch(r'shop_materialpath\d*', p.name()) or raw != p.evalAsString():
                        continue
                    path = posixpath.normpath(posixpath.join(p.node().path(), raw))
            except Exception:
                continue
            if path == old_path or path.startswith(pre):
                replacement = new_path + path[len(old_path):]
                if relative:
                    replacement = posixpath.relpath(replacement, p.node().path())
                with contextlib.suppress(Exception):
                    p.set(replacement)

    def _rebuild_existing_vopnet(self, vopnet, entry, builder, texture_files,
                                 params):
        """Destroy an existing renderer vopnet and rebuild it in-place.

        The new container takes the imported material's name; references that
        pointed at the old container (shop_materialpath, including fixed
        output-node subpaths like .../output) are repointed to the new one.
        """
        parent   = vopnet.parent()
        old_pos  = vopnet.position()
        old_path = vopnet.path()
        old_outputs = self._capture_material_outputs(vopnet)
        old_deps = self._external_dependents(vopnet)
        old_lop_refs = self._capture_lop_material_refs(vopnet, old_deps)
        # Build BEFORE destroying — a failed build (e.g. renderer unavailable)
        # must leave the existing material untouched.
        mat_node = builder.build_material(entry.name, texture_files, params, parent=parent)
        if mat_node is None:
            return None
        # Pre-navigate to parent so Houdini's deferred auto-navigate-on-destroy
        # fires into the same level our post-rebuild cd() targets — not one above.
        try:
            _pane = _active_network_editor()
            if _pane is not None:
                _pane.cd(parent.path())
        except Exception:
            pass
        self._restore_material_outputs(mat_node, old_outputs)
        vopnet.destroy()
        mat_node.setPosition(old_pos)
        try:
            # Destroying the old node freed its name — reclaim the clean one.
            mat_node.setName(_safe_node_name(entry.name), unique_name=True)
        except Exception:
            pass
        _stamp_and_apply_preset(entry, mat_node)
        self._repoint_material_refs(old_path, mat_node.path(), old_deps)
        self._repoint_lop_material_refs(mat_node, old_lop_refs)
        return mat_node

    def _load_material_lop_assign(self, entry, net_pwd, target_node,
                                   builder, texture_files, params, prim_pattern=None):
        """Wire materiallibrary + assignmaterial after *target_node*.

        Called instead of the normal floating-material path when either a
        viewport drop resolved a prim under the cursor (*prim_pattern* given),
        or a reference/sublayer/sopcreate-shaped node is selected in the
        active LOP network.
        """
        tf = {k: v for k, v in texture_files.items() if k != 'file'}

        def build(matlib):
            mat_node = builder.build_material(entry.name, tf, params,
                                              parent=matlib)
            if mat_node is not None:
                _stamp_and_apply_preset(entry, mat_node)
            return mat_node.name() if mat_node is not None else None

        self._lop_assign_material(entry, net_pwd, target_node, build, prim_pattern=prim_pattern)

    def _selected_obj_geo_with_parm(self, parm_name: str):
        """Return selected OBJ-category nodes that have the given parameter."""
        try:
            obj_cat = hou.objNodeTypeCategory()
            return [n for n in hou.selectedNodes()
                    if n.type().category() == obj_cat and n.parm(parm_name) is not None]
        except Exception:
            return []

    def _apply_shot_materialpath(self, geo_targets, mat_node):
        if mat_node is None or not geo_targets:
            return
        path = mat_node.path()
        if self._in_batch:
            self._batch_obj_materials.add(mat_node)
        comp = getattr(self, '_drop_obj_component', None)
        for node in geo_targets:
            try:
                if comp and comp[0] == node and comp[1]:
                    if self._assign_obj_component(node, comp[1], comp[2], mat_node):
                        self._drop_status(mat_node, comp[1], node.path())
                    else:
                        self._note(f'{mat_node.name()}: material created but not assigned to the selected part of {node.name()}.')
                    continue
                if not self._assign_obj_material(node, mat_node):
                    node.parm('shop_materialpath').set(path)
                if comp and comp[0] == node:
                    self._drop_status(mat_node, '', node.path())
            except hou.OperationInterrupted:
                raise
            except hou.Error:
                self._note(f'{mat_node.name()}: material created but not assigned to {node.name()}.')

    @staticmethod
    def _obj_material_sop(node, style='primitive'):
        display = node.displayNode()
        current = display
        downstream = set()
        while current is not None:
            if (current.isHardLocked() or current.isSoftLocked()
                    or not current.isEditableInsideLockedHDA()
                    or set(current.outputs()) - downstream
                    or any(d not in downstream and d != current
                           and not d.path().startswith(current.path() + '/')
                           for d in current.dependents())
                    or (current != display and current == node.renderNode())):
                return None
            if current.type().name() == 'material' and not current.isBypassed():
                if (current.parm('style').evalAsString() != style
                        or current.parm('createstylesheets').evalAsInt()):
                    return None
                controls = [current.parm('num_materials')]
                for i in range(1, controls[0].evalAsInt() + 1):
                    controls.extend(current.parm(f'{name}{i}') for name in
                                    ('group', 'shop_materialpath', 'num_local', 'mergeoverride'))
                if any(p.isLocked() or p.keyframes() or
                       (p.parmTemplate().type() == hou.parmTemplateType.String
                        and p.unexpandedString() != p.evalAsString()) for p in controls):
                    return None
                return current
            # Only these tails preserve both bindings and primitive groups without caching them.
            if current.type().name() not in ('null', 'xform', 'matchsize'):
                return None
            inputs = current.inputs()
            if len(inputs) != 1 or inputs[0] is None:
                return None
            downstream.add(current)
            current = inputs[0]
        return None

    @staticmethod
    def _obj_material_parent(geo_targets):
        for node in geo_targets:
            display = node.displayNode()
            if display is None:
                continue
            for sop in (display,) + display.inputAncestors():
                if sop.type().name() != 'material' or sop.isBypassed():
                    continue
                for i in range(1, sop.parm('num_materials').evalAsInt() + 1):
                    path = sop.parm(f'shop_materialpath{i}').evalAsString()
                    parent = sop.node(posixpath.dirname(path)) if path else None
                    if (parent is not None and parent.type().name() == 'matnet'
                            and parent.isEditable()):
                        return parent
            for child in node.children():
                if child.type().name() == 'matnet' and child.isEditable():
                    return child
        return None

    def _assign_obj_material(self, node, mat_node):
        display = node.displayNode()
        if display is None:
            return False
        geo = display.geometry()
        if geo is None or display.errors():
            raise hou.OperationFailed('Cannot assign material: geometry could not be loaded.')
        style = 'point' if not geo.intrinsicValue('primitivecount') else 'primitive'
        material = self._obj_material_sop(node, style)
        if (material is None and not geo.findPrimAttrib('shop_materialpath')
                and not geo.findPointAttrib('shop_materialpath')
                and not geo.findGlobalAttrib('shop_materialpath')):
            return False
        old_materials = set()
        if material is None:
            render = node.renderNode()
            material = node.createNode('material', 'material')
            material.parm('style').set(style)
            material.setInput(0, display)
            material.setPosition(display.position() + hou.Vector2(0, -1))
            material.setDisplayFlag(True)
            if render == display:
                material.setRenderFlag(True)
            elif render is not None:
                render.setRenderFlag(True)
        else:
            for i in range(1, material.parm('num_materials').evalAsInt() + 1):
                path = material.parm(f'shop_materialpath{i}').evalAsString()
                old = material.node(path) if path else None
                if old is not None and old != mat_node and _is_material_container(old):
                    old_materials.add(old)
        count = material.parm('num_materials').evalAsInt()
        path = material.relativePathTo(mat_node) if self._mat_path_relative else mat_node.path()
        for i in range(1, count + 1):
            material.parm(f'shop_materialpath{i}').set(path)
            material.parm(f'num_local{i}').set(0)
            material.parm(f'mergeoverride{i}').set(0)
        # A final all-primitives slot also covers gaps and future changes to imported groups.
        if not count or material.parm(f'group{count}').evalAsString():
            material.parm('num_materials').set(count + 1)
            material.parm(f'group{count + 1}').set('')
            material.parm(f'shop_materialpath{count + 1}').set(path)
        self._remove_reassigned_materials(old_materials, material, mat_node)
        return True

    def _remove_reassigned_materials(self, old_materials, material, mat_node):
        if hou.takes.rootTake().children():
            return
        old_materials = old_materials - getattr(self, '_batch_obj_materials', set())
        scene_nodes = [n for n in hou.node('/').allSubChildren(recurse_in_locked_nodes=False)
                       if isinstance(n, (hou.ObjNode, hou.SopNode)) or
                       (n.isLockedHDA() and any(isinstance(child, hou.SopNode)
                                               for child in n.allSubChildren()))] if old_materials else ()
        for old in old_materials:
            if (not old.parent().isEditable() or old.outputs()
                    or self._external_dependents(old) - {material}):
                continue
            old_path = old.path()
            referenced = False
            for other in scene_nodes:
                if (other.isLockedHDA() and other.type().name() not in
                        ('material', 'null', 'xform', 'matchsize', 'merge', 'box', 'sphere', 'attribdelete')
                        and any(isinstance(child, hou.SopNode) for child in other.allSubChildren())):
                    referenced = True
                    break
                for parm in other.parms():
                    if not re.fullmatch(r'shop_materialpath\d*', parm.name()):
                        continue
                    if parm.keyframes():
                        referenced = True
                        break
                    value = parm.evalAsString()
                    resolved = posixpath.normpath(posixpath.join(other.path(), value)) if value else ''
                    if resolved == old_path or resolved.startswith(old_path + '/'):
                        referenced = True
                        break
                if referenced:
                    break
                if (not isinstance(other, hou.SopNode)
                        or (not other.isHardLocked() and other.type().name() in
                            ('material', 'null', 'xform', 'matchsize', 'merge', 'box', 'sphere'))):
                    continue
                # Embedded paths are not HOM dependencies; never cook unrelated sources to delete a shader.
                if other.needsToCook():
                    referenced = True
                    break
                geometry = other.geometry()
                if (geometry is None or geometry.containsPrimType(hou.primType.PackedPrim)
                        or geometry.containsPrimType(hou.primType.AlembicRef)):
                    referenced = True
                    break
                for find in (geometry.findPrimAttrib, geometry.findPointAttrib, geometry.findGlobalAttrib):
                    attrib = find('shop_materialpath')
                    if attrib is not None and attrib.dataType() == hou.attribData.String:
                        paths = [posixpath.normpath(posixpath.join(other.path(), value))
                                 for value in attrib.strings() if value]
                        if any(value == old_path or value.startswith(old_path + '/') for value in paths):
                            referenced = True
                            break
                if referenced:
                    break
            if not referenced:
                if old.parent() == mat_node.parent():
                    mat_node.setPosition(old.position())
                old.destroy()

    def _assign_obj_component(self, node, pattern, prim, mat_node):
        """Assign *mat_node* to the *pattern* group through a Material SOP
        inside *node* (the object-level parm can't target a component).
        Reuses the nearest upstream Material SOP whose output actually
        contains the pattern (a merge branch's SOP won't), else appends one
        after the display node; a slot this SOP already owns for the part's
        current material — the one whose group holds the hit *prim* when
        several share it — is retargeted so repeat drops don't pile up slots."""
        try:
            disp = node.displayNode()
            if disp is None:
                return False
            material_sop = None
            for cand in [disp] + list(disp.inputAncestors()):
                if (cand.type().name() == 'material' and not cand.isBypassed()
                        and _globs_any(cand, pattern)):
                    material_sop = cand
                    break
            if material_sop is None:
                material_sop = node.createNode('material', 'material')
                material_sop.setInput(0, disp)
                material_sop.moveToGoodPosition()
                material_sop.setDisplayFlag(True)
                material_sop.setRenderFlag(True)
            mat_path = (material_sop.relativePathTo(mat_node)
                        if self._mat_path_relative else mat_node.path())
            num_parm = material_sop.parm('num_materials')
            count = num_parm.eval() if num_parm is not None else 0
            slot = None
            empty = None
            same_mat = []
            current = _attr_pattern_value(pattern, 'shop_materialpath')
            for i in range(1, count + 1):
                gp = material_sop.parm('group{}'.format(i))
                mp = material_sop.parm('shop_materialpath{}'.format(i))
                if gp is None or mp is None:
                    continue
                if not gp.evalAsString():
                    if not mp.evalAsString() and empty is None:
                        empty = i  # unused default slot
                    continue
                if gp.evalAsString() == pattern:
                    slot = i
                    break
                if current and _same_node_path(material_sop, mp.evalAsString(), current):
                    same_mat.append(i)
            if slot is None and same_mat:
                # Several slots feeding one material (SoulAssetLib's own multipart
                # imports): the one whose group holds the hit prim, else the
                # last (later slots win on evaluation).
                hit = [i for i in same_mat
                       if _globs_prim(material_sop, material_sop.parm('group{}'.format(i)).evalAsString(), prim)]
                slot = hit[0] if hit else same_mat[-1]
            # A retargeted slot keeps its own group (it's what made the part carry
            # its current material); only a reused-empty or appended slot takes the pattern.
            if slot is None:
                slot = empty if empty is not None else count + 1
                if slot > count:
                    num_parm.set(slot)
                material_sop.parm('group{}'.format(slot)).set(pattern)
            material_sop.parm('shop_materialpath{}'.format(slot)).set(mat_path)
            return True
        except Exception:
            return False

    def _drop_status(self, mat_node, part, target):
        try:
            what = "'{}'".format(part) if part else 'whole object'
            flip = ('the whole object' if getattr(self, '_drop_component_default', True)
                    else 'the hit component')
            hou.ui.setStatusMessage('SoulAssetLib: assigned {} to {} of {} — Ctrl+drop assigns {}'.format(
                mat_node.name(), what, target, flip))
        except Exception:
            pass

    def _navigate_to_mat(self, mat_node, geo_targets):
        """Navigate the NE into mat_node's network — skipped when a geo was assigned."""
        if geo_targets or mat_node is None:
            return
        try:
            pane = _active_network_editor()
            if pane is None:
                return
            parent = mat_node.parent()
            if parent is not None:
                pane.cd(parent.path())
            pane.setCurrentNode(mat_node)
        except Exception:
            pass

    @MaterialBuilder.suspend_viewport_updates
    def _load_hdri(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False):
        hdri_path = entry.metadata.get('file', '')
        if not hdri_path:
            return
        net_pwd = _network_editor_pwd()
        if globals().get('_is_cop_network', lambda _p: False)(net_pwd):
            self._load_image_to_cop(net_pwd, entry, hdri_path, use_absolute=use_absolute)
            return
        try:
            in_lop = net_pwd is not None and net_pwd.childTypeCategory() == hou.lopNodeTypeCategory()
        except Exception:
            in_lop = False
        if not use_absolute:
            hdri_path = self._relativize(hdri_path, allow_spaces=in_lop)
        matnet_type = _detect_matnet_context(net_pwd, renderer_name)
        if matnet_type is not None:
            self._load_texture_to_matnet(entry, hdri_path, matnet_type, net_pwd)
            return
        if in_lop:
            with hou.undos.group('SoulAssetLib: Import HDRI'):
                target = getattr(self, '_drop_light_target', None)
                if target is not None and target.parent() == net_pwd and self._set_hdri_texture_only(target, hdri_path):
                    return
                target = net_pwd.createNode('domelight', _safe_node_name(entry.name))
                target.parm('xn__inputstexturefile_r3ah').set(hdri_path)
                position = self._drop_pos_in_network()
                if position is not None:
                    target.setPosition(position)
            return
        if self._assign_file_to_selected_light(hdri_path):
            return
        builder = self._get_builder(renderer_name)
        if builder is not None:
            with hou.undos.group('SoulAssetLib: Import HDRI'):
                builder.build_hdri(entry.name, hdri_path, drop_pos=self._drop_pos_in_network())

    @staticmethod
    def _set_hdri_texture_only(target, file_path):
        node_type = target.type().name()
        names = []
        if node_type.startswith('domelight'):
            names = ['xn__inputstexturefile_r3ah']
        elif node_type.startswith('light::'):
            kind = target.parm('lighttype')
            if kind is not None and kind.eval() == 4:
                names = ['xn__inputstexturefile_r3ah']
        for name in names:
            parm = target.parm(name)
            if parm is not None:
                parm.set(file_path)
                return True
        return False

    def _load_model(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False,
                    parent_override=None, build_instances=True):
        is_atlas = self._entry_is_atlas(entry)
        # Drop directly onto an existing file/usdimport/alembic/gltf/reference node → replace path with $VAR
        if parent_override is None and not is_atlas and self._try_swap_geo_node(entry, renderer_name, use_absolute):
            return
        # Model-with-vars: the plant loader owns the per-Var import.
        if entry.metadata.get('vars') and not is_atlas:
            self._load_plant(entry, renderer_name, use_absolute=use_absolute)
            return
        file_path = entry.metadata.get('file', '')
        if not file_path and not is_atlas:
            return

        resolved_path = ''
        ext = ''
        if file_path:
            resolved_path = file_path if use_absolute else self._relativize(file_path)
            ext = os.path.splitext(resolved_path)[1].lower()
        safe_name = _safe_node_name(entry.name)
        retime_intr = (_anim_retime_intrinsic(entry, file_path)
                       if entry.metadata.get('create_instances') else '')
        if retime_intr in ('instancefile', 'index'):
            # A gapped sequence (missing frames) still collapses to a [min,max]
            # frame_range; the retime walks every frame in that range, so an absent
            # frame yields a file that does not exist and those copies vanish. Warn —
            # the offset assumes a contiguous cache.
            _seq_members = entry.metadata.get('members') or ()
            _seq_fr = entry.metadata.get('frame_range')
            if _seq_fr and len(_seq_members) < int(_seq_fr[1]) - int(_seq_fr[0]) + 1:
                self._note('{}: sequence has missing frames — instances pop where a '
                           'frame is absent (offset assumes a contiguous cache)'.format(entry.name))
        frame_range = entry.metadata.get('frame_range') if is_vdb(file_path) else None
        if frame_range:
            self._note('{}: VDB sequence, frames {}-{}'.format(entry.name, frame_range[0], frame_range[1]))

        # Determine SOP parent — use active geo network if pref is on and user is inside one
        net_pwd = _network_editor_pwd()

        # Solaris / LOPs context → route through the USD loader (bake or
        # sopcreate). Atlases skip this — there's no source mesh on disk
        # to bake/reference, so we always land in a SOP geo network.
        try:
            in_lop = ((self._import_into_active_geo or self._drop_is_viewport)
                      and net_pwd is not None
                      and net_pwd.childTypeCategory() == hou.lopNodeTypeCategory())
        except Exception:
            in_lop = False
        # A multi-part Cargo bridge kit has no Component Builder equivalent of the SOP-side file+merge chain, so land it in /obj instead of _load_model_lop silently importing only the first part.
        if in_lop and len(entry.metadata.get('parts') or []) > 1:
            in_lop = False
            self._note('{}: multi-part kit has no Solaris import yet — imported into /obj'.format(entry.name))
        if in_lop:
            ext = os.path.splitext(file_path)[1].lower()
            is_usd = ext in ('.usd', '.usda', '.usdc', '.usdz')
            if not is_usd and not is_vdb(file_path):
                self._note(f"{entry.name}: {ext} cannot be dropped into Solaris/LOPs")
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                    fmt_name = ext.upper().lstrip('.') or 'Geometry'
                    hou.ui.displayMessage(
                        f"'{entry.name}' ({fmt_name}) cannot be dropped into Solaris / LOPs.\n\n"
                        "FBX, OBJ, and Alembic files are supported in the OBJ / SOP context only.\n"
                        "USD and VDB files can be imported directly into Solaris.",
                        severity=hou.severityType.Warning,
                        title="Context Mismatch"
                    )
                return
            force_material = entry.metadata.pop('_force_material', False)
            with hou.undos.group('SoulAssetLib: Import Model'):
                if is_atlas:
                    self._load_material(entry, renderer_name, use_absolute=use_absolute)
                else:
                    self._load_model_lop(entry, net_pwd, renderer_name, use_absolute,
                                         force_material=force_material)
            return

        # Context validation: VDB volumes belong inside a Geometry network (SOP context),
        # not dropped directly into /obj without entering a geo container first.
        if (is_vdb(file_path) or entry.metadata.get('format') == 'vdb') and parent_override is None:
            if net_pwd is not None and net_pwd.childTypeCategory() == hou.objNodeTypeCategory():
                self._note(f"{entry.name}: VDB dropped directly in /obj — open a Geometry node first")
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                    hou.ui.displayMessage(
                        f"VDB volume asset '{entry.name}' cannot be placed directly into /obj.\n\n"
                        "Please drop inside a Geometry (SOP) node, or enter a Geometry container first.",
                        severity=hou.severityType.Warning,
                        title="Context Mismatch"
                    )
                return
            if net_pwd is not None and net_pwd.childTypeCategory() != hou.sopNodeTypeCategory():
                cat_name = net_pwd.childTypeCategory().name() if net_pwd.childTypeCategory() else 'unknown'
                self._note(f"{entry.name}: VDB incompatible with {cat_name} context")
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                    hou.ui.displayMessage(
                        f"VDB volume asset '{entry.name}' requires a Geometry (SOP) or Solaris (LOP) context.\n\n"
                        f"Current network '{net_pwd.path()}' ({cat_name}) is incompatible.",
                        severity=hou.severityType.Warning,
                        title="Context Mismatch"
                    )
                return

        is_vdb_check = (is_vdb(file_path) or is_vdb(resolved_path)
                        or ext == '.vdb' or entry.metadata.get('format') == 'vdb')
        use_simple = bool(self._simple_import)
        if not is_vdb_check and not is_atlas:
            chosen_mode = self._prompt_sop_geo_import_mode(entry, ext)
            if not chosen_mode:
                return None
            use_simple = (chosen_mode == 'simple')

        with hou.undos.group('SoulAssetLib: Import Model'):
            piece_net = None   # the subnet SoulAssetLib made for OBJ Network mode, never a user's
            # Create Instances scatters the asset from inside the container; piece
            # objects would hide that output and show the un-instanced originals.
            obj_pieces = (self._split_pieces == 'obj' and not use_simple
                          and not entry.metadata.get('create_instances', False))
            if (self._split_pieces == 'obj' and not use_simple
                    and entry.metadata.get('create_instances', False)):
                self._note('{}: Create Instances on — piece objects skipped'.format(entry.name))
            if parent_override is not None:
                parent = parent_override
            elif (not is_atlas and self._import_into_active_geo
                    and net_pwd is not None
                    and net_pwd.childTypeCategory() == hou.sopNodeTypeCategory()):
                parent = net_pwd
            elif (is_atlas and self._import_into_active_geo
                    and net_pwd is not None
                    and net_pwd.childTypeCategory() == hou.sopNodeTypeCategory()):
                parent = net_pwd
            else:
                obj = hou.node('/obj')
                # Object Nodes split: the container and its piece objects share one subnet.
                top = obj.createNode('subnet', safe_name) if obj_pieces else obj
                piece_net = None if top is obj else top
                parent = top.createNode('geo', safe_name, run_init_scripts=True)
                self._apply_renderer_obj_properties(parent, renderer_name)
                # Place at the cursor when the user dropped on /obj's network
                # editor; otherwise fall back to "right of existing".
                obj_drop_pos = self._drop_pos_in_network()
                placed = parent if top is obj else top
                _place_new_obj_node(obj, placed, drop_pos=obj_drop_pos)
                self._apply_drop_world_pos(placed)

            # Snapshot existing children so we can shift the new chain to the right of them
            existing_children = list(parent.children())

            # VDB volumes import as a clean single file SOP with no extra nodes or materials
            is_vdb_asset = (is_vdb(file_path) or is_vdb(resolved_path)
                            or ext == '.vdb' or entry.metadata.get('format') == 'vdb')
            if is_vdb_asset:
                file_node = parent.createNode('file', safe_name)
                file_node.parm('file').set(resolved_path)
                seq_fr = entry.metadata.get('frame_range')
                if entry.metadata.get('is_sequence') or seq_fr or '$F' in resolved_path:
                    with contextlib.suppress(Exception):
                        file_node.parm('loadtype').set('packedseq')
                        if seq_fr:
                            file_node.parmTuple('f').set((seq_fr[0], seq_fr[1]))
                file_node.setDisplayFlag(True)
                file_node.setRenderFlag(True)
                sop_drop_pos = self._drop_pos_in_network() if parent is net_pwd else None
                _place_new_nodes(parent, existing_children, sop_drop_pos,
                                 anchor=file_node, layout=True, nodes=[file_node])
                return file_node

            if not is_atlas:
                if ext in ('.usd', '.usdc', '.usda', '.usdz'):
                    file_node = parent.createNode('usdimport', safe_name)
                    file_node.parm('filepath1').set(resolved_path)
                elif ext == '.abc':
                    file_node = parent.createNode('alembic', safe_name)
                    p = file_node.parm('fileName')
                    if p is not None:
                        p.set(resolved_path)
                elif ext in ('.gltf', '.glb'):
                    file_node = parent.createNode('gltf', safe_name)
                    p = file_node.parm('filename')
                    if p is not None:
                        p.set(resolved_path)
                else:
                    file_node = parent.createNode('file', safe_name)
                    file_node.parm('file').set(resolved_path)
                if use_simple:
                    file_node.setDisplayFlag(True)
                    file_node.setRenderFlag(True)
                    sop_drop_pos = self._drop_pos_in_network() if parent is net_pwd else None
                    _place_new_nodes(parent, existing_children, sop_drop_pos,
                                     anchor=file_node, layout=True, nodes=[file_node])
                    return file_node
                xform = parent.createNode('xform', 'xform')
                xform.setInput(0, file_node)
                xform.parm('scale').set(0.01)
                clean = parent.createNode('clean', 'clean')
                clean.setInput(0, xform)
                clean.setDisplayFlag(True)
                clean.setRenderFlag(True)
                all_nodes = [file_node, xform, clean]
                sop_drop_pos = self._drop_pos_in_network() if parent is net_pwd else None
                _place_new_nodes(parent, existing_children, sop_drop_pos,
                                 anchor=file_node, layout=True, nodes=all_nodes)
                return clean

            pre_nodes: list = []    # extra chain nodes (USD unpack, gltf path strip)
            rigged_upstream = None  # [fbxchar, clip, cycle, evaluate] for the rigged-FBX branch layout
            part_nodes: list = []   # per-part file SOPs feeding a multi-part merge (Cargo bridge only)
            chain_root = None      # set to file_node below, or unpackusd for USD

            # Create the upstream geometry node:
            # - atlas: 1m grid carrier (already in metres)
            # - alembic: alembic SOP
            # - everything else: file SOP
            if retime_intr in ('instancefile', 'index'):
                # animated SEQUENCE in Create Instances, loaded as a Packed Disk
                # Sequence. 'instancefile' (bgeo/bgeo.sc) scatters bare points that
                # each load their own frame — this source is just the material/
                # reference branch. 'index' (.abc) keeps copytopoints and retimes the
                # `index` intrinsic (instancefile is too slow for abc archives).
                file_node = parent.createNode('file', safe_name)
                file_node.parm('file').set(resolved_path)
                with contextlib.suppress(hou.Error):
                    file_node.parm('loadtype').set('packedseq')
                    seq_fr = entry.metadata.get('frame_range')
                    if seq_fr:
                        file_node.parmTuple('f').set((seq_fr[0], seq_fr[1]))
            elif is_atlas:
                file_node = parent.createNode('grid', safe_name)
                try:
                    file_node.parm('orient').set('zx')
                    file_node.parm('sizex').set(1.0)
                    file_node.parm('sizey').set(1.0)
                    file_node.parm('rows').set(2)
                    file_node.parm('cols').set(2)
                except Exception:
                    pass
            elif ext == '.bgeo' and len(entry.metadata.get('parts') or []) > 1:
                # KB3D Cargo bridge kit: shop_materialpath (baked per part) drives _build_model_sop_chain's existing multi-material matching.
                for i, p in enumerate(entry.metadata['parts']):
                    p_resolved = p if use_absolute else self._relativize(p)
                    part_node = parent.createNode('file', '{}_part{}'.format(safe_name, i))
                    part_node.parm('file').set(p_resolved)
                    part_nodes.append(part_node)
                file_node = parent.createNode('merge', safe_name + '_merge')
                for i, part_node in enumerate(part_nodes):
                    file_node.setInput(i, part_node)
            elif ext == '.fbx' and entry.metadata.get('rigged'):
                from .hou_context import make_rigged_fbx_import
                file_node, rigged_upstream = make_rigged_fbx_import(
                    parent, safe_name, resolved_path,
                    loop=bool(entry.metadata.get('loop')))
                pre_nodes.extend(rigged_upstream)
            elif ext == '.abc':
                from .hou_context import make_alembic_import
                file_node = make_alembic_import(parent, safe_name, resolved_path)
            elif ext in ('.gltf', '.glb'):
                from .hou_context import make_gltf_import
                from .libraries.obj_mtl import gltf_slot_attrib
                file_node = make_gltf_import(parent, safe_name, resolved_path,
                                             material_slots=bool(gltf_slot_attrib(entry.metadata)))
                pre_nodes.extend(n for n in file_node.inputs() if n is not None)
            elif ext in ('.usd', '.usdc', '.usda', '.usdz'):
                file_node = parent.createNode('usdimport', safe_name)
                file_node.parm('filepath1').set(resolved_path)
                unpack = parent.createNode('unpackusd', safe_name + '_unpack')
                unpack.setInput(0, file_node)
                pre_nodes.append(unpack)
                chain_root = unpack
            else:
                file_node = parent.createNode('file', safe_name)
                file_node.parm('file').set(resolved_path)

            if chain_root is None:
                chain_root = file_node

            mat_net, new_nodes = self._build_model_sop_chain(
                entry, parent, chain_root, renderer_name, use_absolute
            )

            all_new_sops = part_nodes + [file_node] + pre_nodes + new_nodes

            if obj_pieces:
                self._build_piece_objects(parent, new_nodes, safe_name, renderer_name,
                                          hide_source=parent is not net_pwd, net=piece_net)

            # Instance chain — opt-in via the preview-panel "Create Instances"
            # toggle. Library-agnostic: works for atlas (HDA-emitted index),
            # plant (class from the plant chain's connectivity), and model
            # (uses pre-existing class/name when present, else falls back to
            # variant=0 = whole-asset scatter).
            if (build_instances and entry.metadata.get('create_instances', False)
                    and file_node is not None
                    and new_nodes):
                out_main = new_nodes[-1]   # OUT_<safe_name> from _build_model_sop_chain
                self._build_instance_chain(parent, chain_root, out_main,
                                           entry.asset_type, all_new_sops,
                                           retime_intr=retime_intr,
                                           frame_range=entry.metadata.get('frame_range'),
                                           resolved_path=resolved_path,
                                           own_container=parent is not net_pwd,
                                           measure_range=_effective_bake_frame_range(
                                               entry, entry.metadata.get('file', '')))

            sop_drop_pos = self._drop_pos_in_network() if parent is net_pwd else None
            _place_new_nodes(parent, existing_children, sop_drop_pos,
                             anchor=file_node, layout=True, nodes=all_new_sops)

            if rigged_upstream is not None:
                from .hou_context import layout_rigged_fbx_chain
                with contextlib.suppress(Exception):
                    layout_rigged_fbx_chain(file_node, rigged_upstream)

            # Position matnet 1 unit above its anchor node after layout has settled
            if mat_net is not None:
                try:
                    if self._matnet_placement == 'obj':
                        # /obj coordinates: the OBJ Network subnet, not the container inside it
                        anchor_pos = (piece_net or parent).position()
                    else:
                        # gltf's file_node is the TAIL of make_gltf_import's two-node
                        # chain, so the slot above it already holds the importer.
                        top_y = max((n.position().y() for n in all_new_sops if n is not None),
                                    default=file_node.position().y())
                        anchor_pos = hou.Vector2(file_node.position().x(), top_y)
                    mat_net.setPosition(hou.Vector2(anchor_pos.x(), anchor_pos.y() + 1.0))
                except Exception:
                    pass
            return new_nodes[-1] if new_nodes else None

    def _build_lop_material_sets(self, entry, mat_sets, slots, matlib, mat_prefix,
                                 builder, params, use_absolute):
        """One material per material slot inside *matlib*.

        *slots* are the geometry's raw slot values; a slot with no matching
        texture set still gets a correctly-named blank material, exactly as
        ``_build_model_sop_chain`` does. With no slot attribute on the geometry
        it falls back to the set names themselves.

        Returns {raw slot value: USD material prim path} for
        ``usd_baker.bind_material_subsets``.
        """
        from . import usd_baker
        _rel = ((lambda v: v) if use_absolute
                else (lambda v: self._relativize(v, allow_spaces=True)))
        specs = {mat: {'textures': {k: _rel(v) for k, v in tex.items()},
                       'thin_walled': self._should_thin_wall(entry, tex)}
                 for mat, tex in mat_sets.items()}
        from .libraries import obj_mtl
        for mat, spec in specs.items():
            spec['params'] = obj_mtl.slot_params(entry, mat, params)
        mapping, err = usd_baker.build_slot_materials(
            matlib, slots, specs, builder, params, mat_prefix, label=entry.name)
        if err is not None:
            self._renderer_unavailable = err
        return mapping

    def _create_lop_material_chain(self, entry, net_pwd, geo_node,
                                    renderer_name, use_absolute,
                                    dedicated_matlib=False,
                                    import_scale=None,
                                    force_material=False):
        """Create a ``materiallibrary`` + ``assignmaterial`` chain after *geo_node*.

        When *dedicated_matlib* is False (default), the materiallibrary is
        batch-cached as a sibling node and merged with the geometry stage.

        When *dedicated_matlib* is True, a fresh materiallibrary is wired
        directly after *geo_node* (no merge, no batch sharing) — each asset
        gets its own self-contained chain.

        A multi-material entry takes a different tail: the materiallibrary holds
        one material per set and the SOP->USD importer authors the bindings
        (see ``usd_baker.bind_material_subsets``), so there is no
        ``assignmaterial`` node at all.

        Returns the ``assignmaterial`` node (new tail of the chain), or
        *geo_node* unchanged when material creation is skipped.
        """
        builder = self._get_builder(renderer_name)
        if builder is None:
            return geo_node

        library = entry.library
        if library is None:
            return geo_node

        texture_files = texture_channels(library.get_asset_files(entry))
        mat_sets = mat_channel_sets(entry)
        if not texture_files and not mat_sets and not force_material:
            self._note('{}: no texture set found — geometry only'.format(entry.name))
            return geo_node
        if not use_absolute:
            texture_files = {k: self._relativize(v, allow_spaces=True)
                             for k, v in texture_files.items()}

        params = _entry_build_params(entry)
        params.setdefault('bump_mode', self._bump_mode)
        params.setdefault('material_type', self._material_type)
        params.setdefault('uv_mode', entry.metadata.get('uv_mode', self._uv_mode))
        if import_scale is None:
            import_scale = 1.0 if self._entry_is_atlas(entry) else 0.01
        params.setdefault('import_scale', import_scale)
        if self._should_thin_wall(entry, texture_files):
            params.setdefault('standard_surface', {})['thin_walled'] = 1

        safe_name = _safe_node_name(entry.name)

        # --- materiallibrary ---
        if dedicated_matlib:
            matlib = net_pwd.createNode('materiallibrary',
                                        safe_name + '_materials')
            matlib.setInput(0, geo_node)
        else:
            matlib = self._resolve_batch_matlib(net_pwd)
        if matlib is None:
            return geo_node

        # Override matpathprefix so material prims land at /materials/<name>
        # (the Component Builder default is /ASSET/mtl/).
        mat_prefix = '/materials/'
        p = matlib.parm('matpathprefix')
        if p is not None:
            mat_prefix = p.evalAsString()
            if mat_prefix == '/ASSET/mtl/':
                p.set('/materials/')
                mat_prefix = '/materials/'

        if mat_sets:
            from . import usd_baker
            slot_attrib, slots = usd_baker.sopcreate_material_slots(
                geo_node, _model_slot_attrib(entry) or self._material_assign_attr)
            mapping = self._build_lop_material_sets(
                entry, mat_sets, slots, matlib, mat_prefix, builder, params, use_absolute)
            if not mapping:
                return geo_node
            usd_baker.bind_material_subsets(geo_node, slot_attrib, mapping)
            if dedicated_matlib:
                return matlib
            merge = net_pwd.createNode('merge', safe_name + '_compose')
            merge.setInput(0, geo_node)
            merge.setInput(1, matlib)
            return merge

        try:
            mat_node = builder.build_material(entry.name, texture_files, params,
                                              parent=matlib)
        except RendererUnavailableError as err:
            # Renderer missing — keep the loaded LOP geometry, skip the material.
            self._renderer_unavailable = err
            return geo_node
        if mat_node is None:
            return geo_node

        self._register_lop_material(matlib, mat_node)

        # --- wire assignmaterial ---
        if dedicated_matlib:
            assign_input = matlib
        else:
            merge = net_pwd.createNode('merge', safe_name + '_compose')
            merge.setInput(0, geo_node)
            merge.setInput(1, matlib)
            assign_input = merge

        assign = net_pwd.createNode('assignmaterial', safe_name + '_assign')
        assign.setInput(0, assign_input)

        # Material prim path: matpathprefix + material node name.
        mat_prim_path = '{}{}'.format(mat_prefix, mat_node.name())

        # Geometry root prim — Component Builder uses /<safe_name>.
        geo_prim_pattern = '/{}/*'.format(safe_name)

        # Wire the assignment (parm names confirmed from H21 scan).
        p = assign.parm('nummaterials')
        if p is not None:
            p.set(1)

        p = assign.parm('primpattern1')
        if p is not None:
            p.set(geo_prim_pattern)

        p = assign.parm('matspecpath1')
        if p is not None:
            p.set(mat_prim_path)

        return assign

    def _assign_volume_material(self, entry, parent, material_sop, builder, renderer_name):
        """Volume shader on the material SOP and, when it is still empty, on the geo OBJ."""
        mat_parent = self._resolve_mat_parent(entry.name, parent, append_to_selected=False)
        try:
            mat_node = builder.build_volume_material(entry.name, parent=mat_parent)
        except RendererUnavailableError as err:
            self._renderer_unavailable = err
            return None
        if mat_node is None:
            return None
        mat_path = (material_sop.relativePathTo(mat_node)
                    if self._mat_path_relative else mat_node.path())
        _set_parm(material_sop, 'num_materials', 1)
        _set_parm(material_sop, 'shop_materialpath1', mat_path)
        obj_parm = parent.parm('shop_materialpath')
        if obj_parm is not None and not obj_parm.evalAsString():
            obj_parm.set(mat_node.path())
        return mat_parent

    def _load_volume_lop(self, entry, net_pwd, safe_name, src_abs, renderer_name, use_absolute):
        """Volume LOP referencing the .vdb (USD cannot embed volumes); a sequence is
        authored as frame-range time samples so downstream LOPs stay time-independent."""
        path = src_abs if use_absolute else self._relativize(src_abs, allow_spaces=True)
        prim_path = '/{}'.format(_usd_safe_name(safe_name))
        net_before = set(net_pwd.children())
        vol = net_pwd.createNode('volume', safe_name)
        _set_parm(vol, 'primpath', prim_path)
        _set_parm(vol, 'files', 1)
        _set_parm(vol, 'filepath1', path)
        _set_parm(vol, 'file1_fields', '*')
        frame_range = entry.metadata.get('frame_range') if entry.metadata.get('is_sequence') else None
        if frame_range:
            _set_parm(vol, 'sample_behavior', 'timedep')
            if len(entry.metadata.get('members') or ()) < frame_range[1] - frame_range[0] + 1:
                _set_parm(vol, 'errorformissingfile', 0)   # gapped numbering: warn on the missing frames instead of erroring the whole LOP
            with contextlib.suppress(Exception):
                sample_f = vol.parmTuple('sample_f')
                sample_f.deleteAllKeyframes()   # ships as @fstart/@fend keyframes, which set() alone leaves in place
                sample_f.set((frame_range[0], frame_range[1], 1))
        final_node = vol
        scale = self._import_settings.get('vdb', {}).get('scale', _DEFAULT_IMPORT_SETTINGS['vdb']['scale'])
        if scale != 1.0:
            xf = net_pwd.createNode('xform', safe_name + '_scale')
            xf.setInput(0, vol)
            _set_parm(xf, 'primpattern', prim_path)
            _set_parm(xf, 'scale', scale)
            final_node = xf
        if entry.metadata.get('create_instances'):
            self._note('{}: Create Instances skipped — volumes are not instanced'.format(entry.name))

        builder = self._get_builder(renderer_name)
        if builder is not None:
            matlib = net_pwd.createNode('materiallibrary', safe_name + '_materials')
            matlib.setInput(0, final_node)
            mat_prefix = '/materials/'
            p = matlib.parm('matpathprefix')
            if p is not None:
                mat_prefix = p.evalAsString() or mat_prefix
            try:
                mat_node = builder.build_volume_material(entry.name, parent=matlib)
            except RendererUnavailableError as err:
                self._renderer_unavailable = err
                mat_node = None
            if mat_node is None:
                matlib.destroy()
            else:
                self._register_lop_material(matlib, mat_node)
                assign = net_pwd.createNode('assignmaterial', safe_name + '_assign')
                assign.setInput(0, matlib)
                _set_parm(assign, 'nummaterials', 1)
                _set_parm(assign, 'primpattern1', prim_path)
                _set_parm(assign, 'matspecpath1', mat_prefix + mat_node.name())
                final_node = assign

        final_node = self._apply_drop_world_pos_lop(net_pwd, final_node)
        with contextlib.suppress(Exception):
            final_node.setDisplayFlag(True)
            final_node.setRenderFlag(True)
        _place_new_nodes(net_pwd, net_before, self._drop_pos_in_network(),
                         anchor=final_node, layout=True)
        _place_new_nodes(net_pwd, net_before, self._drop_pos_in_network(),
                         anchor=final_node, layout=True)

    def _make_usd_compose(self, net_pwd, safe_name, path_for_node, loop_abs=None):
        """Create a ``reference::2.0`` or ``sublayer`` LOP for a USD file.

        *loop_abs* (the same file, absolute) appends a Value Clip LOP that repeats
        the animation for the scene range — see :meth:`_add_loop_clip`."""
        # where the asset actually lands on the stage: a reference creates
        # /<safe_name>, a sublayer keeps the file's own defaultPrim (None = ask the
        # clip file), and the loop clip has to be authored on the real path
        stage_prim = None
        if self._usd_compose_mode == 'sublayer':
            node = net_pwd.createNode('sublayer', safe_name)
            for p in ('filepath1', 'filepath', 'file'):
                parm = node.parm(p)
                if parm is not None:
                    parm.set(path_for_node)
                    break
        else:
            node = self._make_usd_reference(net_pwd, safe_name, path_for_node)
            stage_prim = '/{}'.format(_usd_safe_name(safe_name))
        if loop_abs:
            node = self._add_loop_clip(net_pwd, node, safe_name,
                                       loop_abs, path_for_node, stage_prim)
        return node

    def _add_loop_clip(self, net_pwd, upstream, safe_name, clip_abs, path_for_node,
                       stage_prim=None):
        """A ``valueclip`` LOP that loops *upstream*'s animation to the scene end.

        USD has no native loop — the Value Clip LOP authors the clip's times
        repeatedly instead, which is why this rides on top of the reference rather
        than replacing it (the reference supplies the structure, the clip the
        repeated time samples). Returns *upstream* unchanged for a cache with no
        animation to loop. *stage_prim* is where the asset actually landed — a
        reference creates `/<safe_name>`, a sublayer keeps the file's own
        defaultPrim (pass None) — and authoring the clip anywhere else is silent.

        Retime Instances stays compatible: it wraps each prototype in an OUTER
        reference carrying an SdfLayerOffset, and USD composes clip times through
        that — so per-instance offsets still work on a looped asset."""
        from . import usd_baker
        spec = usd_baker.clip_loop_spec(clip_abs)
        if not spec:
            return upstream
        clip_file, clip_prim, start, end = spec
        # a sidecar clip layer keeps the caller's relative/absolute path style
        clip_for_node = path_for_node
        if os.path.basename(clip_file) != os.path.basename(clip_abs):
            clip_for_node = '{}/{}'.format(
                path_for_node.replace('\\', '/').rsplit('/', 1)[0],
                os.path.basename(clip_file))
        node = net_pwd.createNode('valueclip', safe_name + '_loop')
        node.setInput(0, upstream)
        _set_parm(node, 'primpath', stage_prim or clip_prim)
        _set_parm(node, 'clipprimpath', clip_prim)
        _set_parm(node, 'num_clips', 1)
        _set_parm(node, 'clipfile1', clip_for_node)
        # The loop is anchored to the SCENE, not to the clip's baked placement: a
        # library clip sits wherever it was authored (a Mixamo cycle bakes at
        # 1001-1026), which may be entirely outside the scene range, so playing it
        # from $FSTART is the only reading that works in any scene. clipstarttime
        # is where that maps to INSIDE the clip file.
        for parm_name, expr in (('starttime', '$FSTART'), ('loopendtime', '$FEND')):
            p = node.parm(parm_name)
            if p is not None:
                p.setExpression(expr)
        _set_parm(node, 'setclipstarttime', 1)
        _set_parm(node, 'clipstarttime', start)
        # Duration is the clip's frame COUNT; it defaults to 1, which pins every
        # frame to the clip start instead of looping.
        _set_parm(node, 'duration1', end - start + 1)
        _set_parm(node, 'setloopendtime', 1)
        _set_parm(node, 'firstandlastframesmatch',
                  1 if usd_baker.clip_has_seam(clip_abs) else 0)
        return node

    def _make_usd_reference(self, net_pwd, safe_name, path_for_node,
                            node_name=None):
        node = net_pwd.createNode('reference', node_name or safe_name)
        prim = '/{}'.format(_usd_safe_name(safe_name))
        if node.parm('filepath1') is not None:
            node.parm('filepath1').set(path_for_node)
        if node.parm('primpath1') is not None:
            node.parm('primpath1').set(prim)
        if node.parm('primcount1') is not None:
            try:
                node.parm('primcount1').set(1)
            except hou.Error:
                pass
        if node.parm('reftype1') is not None:
            try:
                node.parm('reftype1').set('file')
            except hou.Error:
                pass
        if node.parm('primpath') is not None:
            node.parm('primpath').set(prim)
        if node.parm('primcount') is not None:
            try:
                node.parm('primcount').set(1)
            except hou.Error:
                pass
        if node.parm('createprims') is not None:
            try:
                node.parm('createprims').set(1)
            except hou.Error:
                pass
        if node.parm('parentprimtype') is not None:
            try:
                node.parm('parentprimtype').set('UsdGeomXform')
            except hou.Error:
                try:
                    node.parm('parentprimtype').set('Xform')
                except hou.Error:
                    pass
        return node

    def _scatter_instances_requested(self, entry: AssetEntry) -> bool:
        if (not entry.metadata.get('create_instances', False)
                or entry.metadata.get(
                    'instance_method', self._default_instance_method)
                != SCATTER_INSTANCES):
            return False
        from .hou_context import supports_scatter_instances
        return supports_scatter_instances()

    def _point_instancer_requested(self, entry: AssetEntry) -> bool:
        if (not entry.metadata.get('create_instances', False)
                or entry.metadata.get(
                    'instance_method', self._default_instance_method)
                != POINT_INSTANCER):
            return False
        from .hou_context import supports_point_instancer
        return supports_point_instancer()

    def _instance_chain_builder(self, entry: AssetEntry):
        """The LOP chain builder for *entry*'s chosen instance method.

        Point Instancer and Copy to Points take the same arguments — a Point
        Instancer differs only in the node it drives, not in the SOP points
        network underneath — so the two are interchangeable at every call site."""
        return (self._build_lop_point_instancer_chain
                if self._point_instancer_requested(entry)
                else self._build_lop_instance_chain)

    def _lop_drop_target(self):
        """The LOP network a geometry drop would land in right now, or None —
        the same gate as ``_load_model``'s ``in_lop``, so a crowd only forms
        where its members would have composed into Solaris anyway."""
        net_pwd = _network_editor_pwd()
        try:
            if ((self._import_into_active_geo or self._drop_is_viewport)
                    and net_pwd is not None
                    and net_pwd.childTypeCategory() == hou.lopNodeTypeCategory()):
                return net_pwd
        except Exception:
            pass
        return None

    def sop_instance_group(self, entries):
        if self._lop_drop_target() is not None:
            return [], list(entries)
        # a materiallibrary drop imports materials only (load()'s shortcut) —
        # grouping here would bypass it and import geometry under /obj
        if _material_library_target():
            return [], list(entries)
        from .libraries.user import is_vdb
        group, ids = [], set()
        for entry in entries:
            path = (entry.metadata or {}).get('file', '')
            if (entry.asset_type == 'model' and path
                    and entry.metadata.get('create_instances')
                    and not entry.metadata.get('vars')
                    and not entry.metadata.get('pack_models')
                    and len(entry.metadata.get('parts') or []) <= 1
                    and not entry.metadata.get('is_sequence')
                    and not is_vdb(path)
                    and not is_animated_model_entry(entry)):
                group.append(entry)
                ids.add(id(entry))
        if len(group) < 2:
            return [], list(entries)
        return group, [entry for entry in entries if id(entry) not in ids]

    def load_shared_instances(self, entries, renderer_name, use_absolute=False):
        net_pwd = _network_editor_pwd()
        self._advance_entry_drop_pos()
        if (self._import_into_active_geo and net_pwd is not None
                and net_pwd.childTypeCategory() == hou.sopNodeTypeCategory()):
            parent = net_pwd
        else:
            obj = hou.node('/obj')
            parent = obj.createNode('geo', 'shared_instances', run_init_scripts=True)
            self._apply_renderer_obj_properties(parent, renderer_name)
            _place_new_obj_node(obj, parent, drop_pos=self._drop_pos_in_network())
            self._apply_drop_world_pos(parent)

        sources = []
        for entry in entries:
            if self._ensure_cached(entry) is False:
                continue  # its own warning dialog already explained why
            if sources:
                self._advance_entry_drop_pos()
            try:
                output = self._load_model(entry, renderer_name, use_absolute,
                                          parent_override=parent, build_instances=False)
            except hou.OperationInterrupted:
                raise
            except Exception as exc:
                # one failed member must not sink the rest of the group —
                # same contract as the crowd compose loop (KNOWN_ISSUES: batch guard)
                debug_log.exc('batch_load', always=True, entry=entry.name)
                reason = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
                self._note('{}: load failed — {}'.format(entry.name, reason))
                continue
            if output is None:
                continue
            variant = parent.createNode('attribwrangle',
                                        'variant_{}'.format(_safe_node_name(entry.name)))
            # createNode auto-placement stacks every variant wrangle at the
            # network origin — park each one a step below its own source OUT.
            variant.setPosition(output.position() + hou.Vector2(0.0, -1.13))
            variant.parm('class').set(1)
            variant.parm('snippet').set('i@index = {};'.format(len(sources)))
            variant.setInput(0, output)
            output.setDisplayFlag(False)
            output.setRenderFlag(False)
            sources.append(variant)
        if not sources:
            # nothing landed — take the empty container back out of the scene
            if parent is not net_pwd:
                with contextlib.suppress(Exception):
                    parent.destroy()
            return

        before_shared = list(parent.children())
        merged = parent.createNode('merge', 'instance_sources')
        for index, source in enumerate(sources):
            merged.setInput(index, source)
        out_source = parent.createNode('null', 'OUT_sources')
        out_source.setInput(0, merged)
        shared_nodes = [merged, out_source]
        self._build_instance_chain(parent, merged, out_source, 'batch', shared_nodes,
                                   own_container=parent is not net_pwd)

        def cluster_node(base):
            for n in shared_nodes:
                name = n.name()
                if name == base or (name.startswith(base) and name[len(base):].isdigit()):
                    return n
            return None

        # layoutChildren parks the merge at the top of its island, ABOVE the
        # chains feeding it. Anchor off the wrangle row instead so the setup
        # reads like the single-model drop: merge level with its sources,
        # scatter stream above it, copies falling out the bottom.
        y0 = sources[0].position().y()
        x0 = max(n.position().x() for n in before_shared) + 3.0
        step = 1.13
        merged.setPosition(hou.Vector2(x0, y0))
        out_source.setPosition(hou.Vector2(x0, y0 - step))
        for node, pos in (
                (cluster_node('attribwrangle_normalize_variant'), (x0, y0 - 2 * step)),
                (cluster_node('copytopoints'), (x0 + 1.4, y0 - 3 * step)),
                (cluster_node('OUT_{}_instances'.format(merged.name())),
                 (x0 + 1.4, y0 - 4 * step)),
                (cluster_node('scatter_grid'), (x0 + 2.8, y0 + 6 * step)),
                (cluster_node('normal1'), (x0 + 2.8, y0 + 5 * step)),
                (cluster_node('scatter_default_points'), (x0 + 2.8, y0 + 4 * step)),
                (cluster_node('switch_points_source'), (x0 + 3.93, y0 + 3 * step)),
                (cluster_node('attribwrangle_scatter_attribs'), (x0 + 3.93, y0 + 2 * step)),
                (cluster_node('attribwrangle_wind'), (x0 + 3.93, y0 + step)),
                (cluster_node('WIRE_USER_POINTS_HERE'), (x0 + 5.06, y0 + 4 * step)),
        ):
            if node is not None:
                node.setPosition(hou.Vector2(*pos))

    def instance_crowd_group(self, entries):
        """Split *entries* into ``(group, rest)``: 2+ Create-Instances models
        merge into ONE shared Solaris setup (:meth:`load_merged_crowd`) —
        an animated member makes it a retimed crowd, an all-static selection
        shares one instancer, and a Scatter-Instances selection shares one
        scatter; everything else loads per-entry as today. Kit detection is NOT
        here (it costs a geometry load) — packs peel post-compose inside the
        merged loader.

        A group is one instance METHOD, and the Copy-to-Points route is tried
        first: any batch that crowds today crowds exactly as it did, and only a
        selection it cannot take forms the Point-Instancer or Scatter-Instances
        group instead."""
        if self._lop_drop_target() is None:
            return [], list(entries)
        from .libraries.user import is_vdb

        def groupable(e):
            path = (e.metadata or {}).get('file', '')
            return (e.asset_type == 'model' and path
                    and not e.metadata.get('vars')
                    and not e.metadata.get('pack_models')
                    # _load_model routes multi-part Cargo kits to /obj — the
                    # Solaris loader imports only their first part
                    and len(e.metadata.get('parts') or []) <= 1
                    # volumes compose through their own LOP loader, which returns no ctx
                    and not is_vdb(path)
                    and e.metadata.get('create_instances', False))

        def method_of(e):
            if self._scatter_instances_requested(e):
                return SCATTER_INSTANCES
            if self._point_instancer_requested(e):
                return POINT_INSTANCER
            return DEFAULT_INSTANCE_METHOD

        for method in (DEFAULT_INSTANCE_METHOD, POINT_INSTANCER, SCATTER_INSTANCES):
            group = [e for e in entries if groupable(e) and method_of(e) == method]
            if len(group) >= 2:
                ids = {id(e) for e in group}
                return group, [e for e in entries if id(e) not in ids]
        return [], list(entries)

    def instance_crowd_groups(self, entries):
        """Every shared setup *entries* can form, and the leftovers.

        One group per METHOD but not one per drop: a selection holding two
        Copy-to-Points cards AND two Scatter-Instances cards forms both, because
        grouping only the first left the second pair to per-entry chains — a
        card's setup then depended on how many unrelated cards were selected
        beside it. The first group keeps Copy-to-Points precedence, exactly as a
        single group always did. Termination is by construction: every round takes
        2+ entries out of the remainder, and a round that cannot form a group ends
        the loop with the remainder untouched."""
        groups, rest = [], list(entries)
        while True:
            group, rest = self.instance_crowd_group(rest)
            if not group:
                return groups, rest
            groups.append(group)

    def _single_usd_node_enabled(self):
        override = getattr(self, '_batch_single_usd_node', None)
        return self._combine_crowd_references if override is None else bool(override)

    def usd_compose_group(self, entries):
        entries = list(entries)
        if (not self._single_usd_node_enabled() or self._lop_drop_target() is None
                or _material_library_target()):
            return [], entries
        from .libraries.user import is_vdb
        group = []
        for entry in entries:
            meta = entry.metadata or {}
            path = meta.get('file', '')
            if (entry.asset_type in ('model', 'plant')
                    and (path or meta.get('vars') or meta.get('usd_vars'))
                    and not meta.get('create_instances')
                    and not meta.get('pack_models')
                    and len(meta.get('parts') or []) <= 1
                    and not is_vdb(path)):
                group.append(entry)
        if len(group) < 2:
            return [], entries
        ids = {id(entry) for entry in group}
        return group, [entry for entry in entries if id(entry) not in ids]

    def _ordinary_usd_sources(self, node):
        kind = node.type().name().split('::', 1)[0]
        if kind not in ('reference', 'sublayer'):
            return None
        sources, namespace = [], {}
        from pxr import Usd
        for index in range(1, node.parm('num_files').evalAsInt() + 1):
            parm = node.parm('filepath{}'.format(index))
            path = parm.unexpandedString()
            if not path:
                return None
            if kind == 'reference':
                root = node.parm('primpath{}'.format(index)).unexpandedString()
                if not root or root in namespace:
                    return None
                namespace[root] = 'Xform'
            else:
                stage = Usd.Stage.Open(parm.evalAsString(), load=Usd.Stage.LoadNone)
                if stage is None:
                    return None
                pending = list(stage.GetPseudoRoot().GetAllChildren())
                while pending:
                    prim = pending.pop()
                    prim_path = prim.GetPath().pathString
                    prim_type = prim.GetTypeName()
                    if (prim_type == 'Scope' and (prim.HasAuthoredPayloads()
                                                 or prim.HasVariantSets()
                                                 or prim.GetAuthoredProperties()
                                                 or set(prim.GetAllAuthoredMetadata())
                                                 - {'typeName', 'specifier'})):
                        prim_type = 'OpaqueScope'
                    if (prim_path in namespace
                            and (prim_type != 'Scope' or namespace[prim_path] != 'Scope')):
                        return None
                    namespace[prim_path] = prim_type
                    if prim_type == 'Scope':
                        pending.extend(prim.GetAllChildren())
                root = None
            sources.append((root, path))
        return (kind, sources, namespace) if sources else None

    def load_combined_usd(self, entries, renderer_name, use_absolute=False):
        entries = list(entries)
        group, rest = self.usd_compose_group(entries)

        def failed(entry, error):
            debug_log.exc('batch_load', always=True, entry=entry.name)
            reason = (str(error).strip().splitlines() or [type(error).__name__])[0]
            self._note('{}: load failed, {}'.format(entry.name, reason))

        for entry in rest:
            try:
                self.load(entry, renderer_name, use_absolute)
            except hou.OperationInterrupted:
                raise
            except Exception as exc:
                failed(entry, exc)
            finally:
                entry.metadata.pop('_force_material', None)
        if not group:
            return
        net_pwd = self._lop_drop_target()
        composed = []
        finished = set()

        def finish_pending():
            for _, ctx in composed:
                if id(ctx) not in finished:
                    with contextlib.suppress(Exception):
                        self._finish_ordinary_usd(net_pwd, ctx['final_node'],
                                                  ctx['owned'], ctx['position'],
                                                  world_index=ctx['world_index'])

        with hou.undos.group('SoulAssetLib: Import Model'):
            for entry in group:
                force_material = entry.metadata.pop('_force_material', False)
                try:
                    if self._ensure_cached(entry) is False:
                        continue
                    self._advance_entry_drop_pos()
                    position = self._drop_pos_in_network()
                    before = set(net_pwd.children())
                    if entry.metadata.get('usd_vars'):
                        ctx = self._load_usd_plant_lop(
                            entry, entry.metadata['usd_vars'], _safe_node_name(entry.name),
                            net_pwd, use_absolute, compose_only=True)
                    elif entry.metadata.get('vars'):
                        vars_data, selected_lod = plant_bake_plan(entry)
                        fbx_paths = []
                        for var in vars_data:
                            lods = var.get('lods') or []
                            chosen = next((lod for lod in lods if lod.get('lod') == selected_lod),
                                          min(lods, key=lambda lod: lod['lod']) if lods else {})
                            if chosen.get('fbx'):
                                fbx_paths.append((chosen['fbx'], 'Var{}'.format(var['var'])))
                        if not fbx_paths:
                            ctx = self._load_model_lop(
                                entry, net_pwd, renderer_name, use_absolute,
                                force_material=force_material, compose_only=True)
                        else:
                            ctx = self._load_plant_lop(
                                entry, vars_data, selected_lod, fbx_paths, net_pwd,
                                renderer_name, use_absolute, compose_only=True)
                    else:
                        ctx = self._load_model_lop(
                            entry, net_pwd, renderer_name, use_absolute,
                            force_material=force_material, compose_only=True)
                    if ctx is not None:
                        ctx['owned'] = set(net_pwd.children()) - before
                        ctx['position'] = position
                        ctx['world_index'] = self._world_drop_index
                        if self._drop_world_pos is not None:
                            self._world_drop_index += 1
                        composed.append((entry, ctx))
                except hou.OperationInterrupted:
                    finish_pending()
                    raise
                except Exception as exc:
                    failed(entry, exc)

            buckets, singles = {}, []
            for entry, ctx in composed:
                try:
                    spec = self._ordinary_usd_sources(ctx['final_node'])
                    if spec is not None and self._drop_world_pos is not None:
                        from pxr import UsdGeom
                        roots = []
                        pending = list(ctx['final_node'].stage().GetPseudoRoot().GetAllChildren())
                        while pending:
                            prim = pending.pop()
                            if UsdGeom.Xformable(prim):
                                roots.append(prim.GetPath().pathString)
                            else:
                                pending.extend(prim.GetAllChildren())
                        ctx['world_roots'] = roots
                except hou.OperationInterrupted:
                    finish_pending()
                    raise
                except Exception:
                    spec = None
                if spec is None:
                    singles.append((entry, ctx))
                    continue
                kind, sources, namespace = spec
                bucket = buckets.setdefault(kind, [])
                booked = {path: typ for _, _, _, ns in bucket for path, typ in ns.items()}
                if any(path in booked and (typ != 'Scope' or booked[path] != 'Scope')
                       for path, typ in namespace.items()):
                    singles.append((entry, ctx))
                else:
                    bucket.append((entry, ctx, sources, namespace))

            for kind, members in buckets.items():
                if len(members) < 2:
                    singles.extend((entry, ctx) for entry, ctx, _, _ in members)
                    continue
                combined = None
                before_combined = set(net_pwd.children())
                try:
                    combined = net_pwd.createNode(kind)
                    sources = [source for _, _, paths, _ in members for source in paths]
                    combined.parm('num_files').set(len(sources))
                    for index, (root, path) in enumerate(sources, start=1):
                        combined.parm('filepath{}'.format(index)).set(path)
                        if kind == 'reference':
                            combined.parm('primpath{}'.format(index)).set(root)
                    owned = {combined}
                    tail = combined
                    for _, ctx, _, _ in members:
                        owned.update(ctx['owned'] - {ctx['final_node']})
                        if self._drop_world_pos is not None:
                            tail = self._apply_drop_world_pos_lop(
                                net_pwd, tail, primpattern=' '.join(ctx['world_roots']),
                                world_index=ctx['world_index'])
                            owned.add(tail)
                    self._finish_ordinary_usd(net_pwd, tail, owned, members[0][1]['position'],
                                              apply_world=False)
                except hou.OperationInterrupted:
                    for node in set(net_pwd.children()) - before_combined:
                        with contextlib.suppress(Exception):
                            node.destroy()
                    finish_pending()
                    raise
                except Exception:
                    for node in set(net_pwd.children()) - before_combined:
                        with contextlib.suppress(Exception):
                            node.destroy()
                    singles.extend((entry, ctx) for entry, ctx, _, _ in members)
                    continue
                for _, ctx, _, _ in members:
                    ctx['final_node'].destroy()
                    finished.add(id(ctx))

            for entry, ctx in singles:
                try:
                    self._finish_ordinary_usd(net_pwd, ctx['final_node'],
                                              ctx['owned'], ctx['position'],
                                              world_index=ctx['world_index'])
                    finished.add(id(ctx))
                except hou.OperationInterrupted:
                    finish_pending()
                    raise
                except Exception as exc:
                    failed(entry, exc)

    def _finish_ordinary_usd(self, net_pwd, node, owned, position,
                             apply_world=True, world_index=None):
        before = set(net_pwd.children()) - owned
        if apply_world:
            node = self._apply_drop_world_pos_lop(net_pwd, node, world_index=world_index)
        node.setDisplayFlag(True)
        _place_new_nodes(net_pwd, before, position, anchor=node, layout=True)

    def _combine_crowd_sources(self, net_pwd, members):
        """ONE multi-entry ``reference``/``sublayer`` LOP carrying every member, or
        None when they can't share one node.

        Eligibility is the member's compose TAIL being a plain file compose — a
        ``reference`` or a ``sublayer``, and all members the SAME kind, since one
        node cannot be both. A live ``sopcreate``/``componentoutput`` chain, a Loop
        ``valueclip`` and an explore-variants node disqualify themselves: the first
        has no file to list, the rest are not a file compose at all.

        The node is left UNNAMED so Houdini gives it its own default
        (``reference1``/``sublayer1``): a crowd is many assets, so naming it after
        whichever one happened to be selected first says nothing useful.

        ``num_files`` is set FIRST: it is the multiparm's count, and it creates the
        per-entry ``filepath#``/``primpath#`` parms — authoring those before it
        silently does nothing, and the parms do not exist to set at all. Per-entry
        ``createprims#``/``primcount#``/``reftype#`` already hold the values a
        single-entry reference authors, so only the path and the destination root
        are written. A sublayer takes NO destination prim: it keeps each file's own
        namespace, which is what ``_sublayer_ns_paths`` collision-checks.
        """
        kinds = set()
        sources = []
        for _, ctx, root in members:
            node = ctx['final_node']
            try:
                kind = node.type().name().split('::', 1)[0]
                if kind not in ('reference', 'sublayer'):
                    return None
                # `unexpandedString`, never `evalAsString`: the member's path is a
                # `$HIP`/`$VAR` token unless Force Absolute File Paths is on, and
                # evalAsString would resolve it to an absolute path in the node
                path = node.parm('filepath1').unexpandedString()
            except Exception:
                return None
            if not path:
                return None
            kinds.add(kind)
            sources.append((root, path))
        if len(sources) < 2 or len(kinds) != 1:
            return None

        kind = kinds.pop()
        ref = net_pwd.createNode(kind)
        ref.parm('num_files').set(len(sources))
        for index, (root, path) in enumerate(sources, start=1):
            if kind == 'reference':
                ref.parm('primpath{}'.format(index)).set(root)
            ref.parm('filepath{}'.format(index)).set(path)
        return ref

    def load_merged_crowd(self, entries, renderer_name, use_absolute=False):
        """One merged Solaris instancer for *entries*: one scatter, one
        instancer mixing every composed asset — an animated member adds the
        shared Cache + retime whose Bucket Count / Seed spread each copy
        across its OWN asset's clip span; an all-static selection just
        shares the one instancer.

        Kits and stage-root collisions peel to per-entry chains — suffixing a
        colliding root never fixes a sublayer-mode compose, and a peeled member
        never builds a Franken-prim. The prototype readback must be a strict
        bijection onto the member roots; anything else peels the whole crowd
        rather than guess a span (a wrong span is silent wrong animation)."""
        net_pwd = self._lop_drop_target()
        if net_pwd is None or len(entries) < 2:
            return
        from . import usd_baker
        animated = any(is_animated_model_entry(e) for e in entries)
        self._advance_entry_drop_pos()
        # peels advance the batch cursor for their own slots — the crowd must
        # keep THIS one, or it lands on top of the last peeled chain
        crowd_pos = self._drop_pos_in_network()
        net_before = set(net_pwd.children())

        def failed_member(entry, error):
            debug_log.exc('batch_load', always=True, entry=entry.name)
            reason = (str(error).strip().splitlines() or [type(error).__name__])[0]
            self._note('{}: load failed \u2014 {}'.format(entry.name, reason))

        with hou.undos.group('SoulAssetLib: Import Crowd' if animated
                             else 'SoulAssetLib: Import Instances'):
            composed = []
            for e in entries:
                # consume the transient flags BEFORE anything can skip this
                # member — a crowd member never passes through load(), whose
                # finally block normally owns this cleanup
                force_material = e.metadata.pop('_force_material', False)
                if self._ensure_cached(e) is False:
                    continue  # its own warning dialog already explained why
                pre = set(net_pwd.children())
                try:
                    ctx = self._load_model_lop(
                        e, net_pwd, renderer_name, use_absolute,
                        force_material=force_material, compose_only=True)
                except hou.OperationInterrupted:
                    raise
                except Exception as exc:
                    failed_member(e, exc)
                    continue
                if ctx is None:
                    self._note('{}: import failed — left out of the shared '
                               'instance setup'.format(e.name))
                    continue
                ctx['owned'] = set(net_pwd.children()) - pre
                composed.append((e, ctx))

            placed = set()

            def peel(e, ctx):
                # placement must cover exactly this member's compose + chain
                # nodes — its ctx['net_before'] snapshot predates every later
                # member's compose, so using it directly would sweep them in
                self._advance_entry_drop_pos()
                ctx['net_before'] = set(net_pwd.children()) - ctx['owned']
                pre = set(net_pwd.children())
                try:
                    self._finish_lop_instances(net_pwd, ctx)
                except hou.OperationInterrupted:
                    raise
                except Exception as exc:
                    failed_member(e, exc)
                finally:
                    placed.update(ctx['owned'] | (set(net_pwd.children()) - pre))

            if self._usd_compose_mode == 'sublayer':
                for _, ctx in composed:
                    ctx['ns'] = _sublayer_ns_paths(ctx['anim_cache'])

            native = self._scatter_instances_requested(entries[0])
            # a scatter batch retimes its copies with ONE bucket spread, so its
            # animated members must cover the same number of frames — the
            # copy-to-points route carries a per-member span instead, and the native
            # route cannot: the retime's SOP cloud holds no prototype id, and the
            # node has no per-prototype range mode (measured, H22.0.429)
            native_span = None
            merged, roots, booked = [], set(), []   # booked: [(root, ns paths)]
            for e, ctx in composed:
                root = self._lop_default_prim_path(ctx['final_node'],
                                                   ctx['safe_name'])
                span = (_clip_span(usd_baker.clip_loop_spec(ctx['anim_cache']))
                        if native and ctx['anim_cache'] else 0)
                if native and span and native_span and span != native_span:
                    self._note('{}: clip is {:.0f} frames where the shared ones are '
                               '{:.0f} — kept its own instance chain'.format(
                                   e.name, span, native_span))
                    peel(e, ctx)
                elif self._pack_prototypes_scope(ctx['final_node'], root):
                    self._note('{}: asset pack — kept out of the shared instance setup, '
                               'with its own per-model instance chain'.format(e.name))
                    peel(e, ctx)
                elif ctx['anim_cache'] is None and is_animated_model_entry(e):
                    # a live (non-cached) animated import can't be retimed
                    # inside a crowd either — peel so _finish_lop_instances
                    # builds its own chain AND emits its baked-USD warning
                    peel(e, ctx)
                elif root in roots:
                    self._note('{}: shares the stage root {} with another '
                               'selected asset — kept its own instance '
                               'chain'.format(e.name, root))
                    peel(e, ctx)
                elif next((p for _, prev in booked
                           for p in ctx.get('ns', ()) if p in prev), None):
                    shared = next(p for _, prev in booked
                                  for p in ctx.get('ns', ()) if p in prev)
                    self._note('{}: would merge onto {} already authored by '
                               'another selected asset — kept its own '
                               'instance chain'.format(e.name, shared))
                    peel(e, ctx)
                else:
                    if span:
                        native_span = span
                    roots.add(root)
                    booked.append((root, ctx.get('ns', set())))
                    merged.append((e, ctx, root))
            if len(merged) < 2:
                for e, ctx, _ in merged:
                    peel(e, ctx)
                return

            spans, retime_range, grid = [], None, None
            for e, ctx, root in merged:
                spec = (usd_baker.clip_loop_spec(ctx['anim_cache'])
                        if ctx['anim_cache'] else None)
                member_span = _clip_span(spec)
                spans.append(member_span)
                if spec and (retime_range is None
                             or member_span > retime_range[1] - retime_range[0] + 1):
                    retime_range = (int(spec[2]), int(spec[3]))
                size, npts = _instance_scatter_grid(
                    ctx['final_node'], spec[2] if spec else None, prim_path=root)
                if grid is None or size > grid[0]:
                    grid = (size, npts)

            crowd_name = merged[0][1]['safe_name'] + (
                '_crowd' if any(spans) else '_instances')
            pre_chain = set(net_pwd.children())
            combined = None
            if self._single_usd_node_enabled():
                combined = self._combine_crowd_sources(net_pwd, merged)
                if combined is None:
                    self._note('{}: one node each — a live import or a Loop clip '
                               'can\'t share one node'.format(
                                   ', '.join(e.name for e, _, _ in merged)))
            if combined is not None:
                tail = combined
            else:
                # neutral, like the combined node it stands in for — and for the
                # same reason: a crowd is many assets, so no member's name fits
                tail = net_pwd.createNode('merge')
                for i, (_, ctx, _) in enumerate(merged):
                    tail.setInput(i, ctx['final_node'])
            if native:
                # a Scatter-Instances batch shares ONE scatter: one surface, one
                # node whose prototype set spans every member. Probed on
                # H22.0.429 — an explicit multi-root pattern collects the combined
                # node's stage-root members exactly as the single drop's one root
                # does, copies included with their materials.
                inst = self._build_lop_scatter_instances_chain(
                    net_pwd, tail, crowd_name,
                    ' '.join(r for _, _, r in merged),
                    grid_override=grid, neutral_names=True)
            else:
                inst = self._instance_chain_builder(entries[0])(
                    net_pwd, tail, crowd_name,
                    proto_include_pattern=' '.join(r for _, _, r in merged),
                    n_variants=len(merged),
                    grid_override=grid,
                    neutral_names=True)
            # readback: the instancer's own prototype order, not the pattern's
            inst_path = _instancer_prim_path(inst)
            targets = _instancer_prototype_paths(inst)
            expected = {inst_path + '/Prototypes' + root: root
                        for _, _, root in merged}
            if len(targets) != len(expected) or set(targets) != set(expected):
                for n in set(net_pwd.children()) - pre_chain:
                    n.destroy()
                for e, ctx, root in merged:
                    self._note('{}: shared instance setup could not be matched to its '
                               'prototypes — built its own instance chain '
                               'instead'.format(e.name))
                    peel(e, ctx)
                return
            # past the readback the combined node speaks for every member, so the
            # per-member references it was built from go (the peel path above still
            # needed them alive, which is why this is not done at build time)
            if combined is not None:
                for _, ctx, _ in merged:
                    ctx['final_node'].destroy()
            span_by_root = {root: s for (_, _, root), s in zip(merged, spans)}
            ordered = [span_by_root[expected[t]] for t in targets]

            retimed = any(ordered)
            if retimed and native:
                # a Scatter-Instances batch has no scatter wrangle to hang the
                # per-member spans off — the node assigns its own prototypes — so
                # it keeps the single native drop's uniform bucket spread, over
                # the widest member's range.
                inst = self._add_instance_retime(
                    net_pwd, inst, crowd_name, retime_range, neutral=True)
            elif retimed:
                inst = self._add_instance_retime(
                    net_pwd, inst, crowd_name, retime_range,
                    spans=ordered,
                    scatter_wrangle=_instancer_scatter_wrangle(inst),
                    neutral=True)

            final_node = self._apply_drop_world_pos_lop(net_pwd, inst)
            try:
                final_node.setDisplayFlag(True)
                final_node.setRenderFlag(True)
            except Exception:
                pass
            _place_new_nodes(net_pwd, net_before | placed, crowd_pos,
                             anchor=final_node, layout=True)
            if native and retimed:
                self._note('{}: one shared Scatter Instances setup. Adjust playback '
                           'with the timing controls on the Retime Instances node.'.format(
                               ', '.join(e.name for e, _, _ in merged)))
            elif native:
                self._note('{}: one shared Scatter Instances setup — every selected '
                           'asset scatters together'.format(
                               ', '.join(e.name for e, _, _ in merged)))
            elif retimed:
                # names the node by TYPE, not by its own name: a crowd's nodes are
                # neutral now, so interpolating `final_node.name()` would read
                # "on retimeinstances1" — the node type is what the user can find
                self._note('{}: one shared instancer. Adjust playback with the '
                           'timing controls on the Retime Instances node.'.format(
                               ', '.join(e.name for e, _, _ in merged)))
            elif animated:
                self._note('{}: one shared instancer — static instances '
                           'need no retime'.format(
                               ', '.join(e.name for e, _, _ in merged)))
            else:
                self._note('{}: one shared instancer — every selected asset '
                           'scatters from one setup'.format(
                               ', '.join(e.name for e, _, _ in merged)))

    @staticmethod
    def _lop_default_prim_path(node, fallback_name):
        try:
            prim = node.stage().GetDefaultPrim()
            if prim and prim.IsValid():
                return str(prim.GetPath())
        except Exception:
            pass
        return '/{}'.format(_usd_safe_name(fallback_name))

    @staticmethod
    def _pack_prototypes_scope(node, root_path):
        """``<root_path>/Prototypes`` if that is a baked pack's model scope, else ''.

        Keyed off the pattern the caller already resolved rather than the stage's
        default prim: a ``reference::2.0`` compose lands the pack under its own
        node-named root and need not author a defaultPrim at all. The literal
        matches ``usd_baker.PACK_PROTOTYPES`` — importing it here would drag
        usd_baker's hou-heavy import chain into every scatter.
        """
        if not root_path or '*' in root_path:
            return ''
        path = root_path.rstrip('/') + '/Prototypes'
        try:
            protos = node.stage().GetPrimAtPath(path)
            if protos and protos.IsValid() and protos.GetChildren():
                return path
        except Exception:
            pass
        return ''

    def _explode_lop_geo_variants(self, net_pwd, prototype_node,
                                  safe_name, variant_names):
        proto_pattern = self._lop_default_prim_path(prototype_node, safe_name)
        if not variant_names:
            return prototype_node, proto_pattern
        explored = net_pwd.createNode(
            'explorevariants', _usd_safe_name(safe_name) + '_prototypes_exploded')
        explored.setInput(0, prototype_node)
        _set_parm(explored, 'mode', 0)
        _set_parm(explored, 'primpattern', proto_pattern)
        _set_parm(explored, 'variantsetfilter', 'geo')
        _set_parm(explored, 'variantfilter', ' '.join(variant_names))
        _set_parm(explored, 'primpath', '/')
        _set_parm(explored, 'flatten', 1)
        return explored, '/*'

    @staticmethod
    def _pack_proto_paths(node, pack_scope, pack_models):
        """The kit's model prims under *pack_scope* — every one, or the chosen few.

        ``pack_models`` of None means no choice was made, so every model scatters;
        an empty LIST is somebody unticking them all in the picker and stays empty.
        Either way the selection is filtered against the live stage, never trusted:
        it was made against whatever was baked when the picker last opened, and a
        re-bake can rename or drop a group.

        Matched on the model's LEAF NAME, never the full path: the picker stores
        paths read from the baked FILE (`/<pack stem>/Prototypes/<Model>`), while
        a `reference` compose lands the same models under the NODE's name
        (`/<safe name>/Prototypes/<Model>`) — comparing paths silently matched
        nothing there, and only a `sublayer` compose, which keeps the file's own
        root, happened to agree.
        """
        try:
            protos = node.stage().GetPrimAtPath(pack_scope)
            available = [str(p.GetPath()) for p in protos.GetChildren()]
        except Exception:
            return []
        if pack_models is None:
            return available
        chosen = {str(p).rsplit('/', 1)[-1] for p in pack_models}
        return [p for p in available if p.rsplit('/', 1)[-1] in chosen]

    @staticmethod
    def _pack_model_sources(node, proto_paths, pack_file=''):
        """``[(file, prim path inside it)]`` for the kit's models.

        The prim path is why this reads the stage: the compose node may have
        landed the kit under a different root prim than the one the bake wrote.
        The file is *pack_file*, falling back to whichever layer holds the model
        (the pack's payload sidecar) — a live, unbaked pack has only anonymous
        layers and drops out of the pack route here, its models existing nowhere
        a reference could point at.
        """
        sources = []
        for path in proto_paths:
            try:
                prim = node.stage().GetPrimAtPath(path)
                spec = next(sp for sp in prim.GetPrimStack()
                            if not sp.layer.anonymous)
            except Exception:
                continue
            sources.append((pack_file or spec.layer.identifier, str(spec.path)))
        return sources

    def _root_pack_prototypes(self, net_pwd, usd_name, source, proto_paths,
                              pack_file=''):
        """Root-level stand-ins for the kit's models, and the paths they land on.

        Two constraints meet here, both measured on H22.0.368. ``scatterinstances``
        silently takes NO prototypes from a nested prim — every pattern that works
        (a model root, the plant route's exploded ``/*``) is stage-root-level,
        while a kit's components live under ``/<pack>/Prototypes``. And the stand-in
        cannot be an internal reference: the node copies the prototype prim into its
        own output stage, where ``/<pack>`` does not exist, so an internal arc
        dangles and the prototype arrives empty. Referencing the pack FILE per model
        is what survives the copy — the same arc a single-model gallery card uses.
        """
        sources = self._pack_model_sources(source, proto_paths, pack_file)
        if not sources:
            return source, []
        node = net_pwd.createNode('reference', usd_name + '_kit_prototypes')
        node.setInput(0, source)
        _set_parm(node, 'num_files', len(sources))
        roots = []
        for index, (layer, prim_path) in enumerate(sources, start=1):
            root = '/{}'.format(_usd_safe_name(prim_path.rsplit('/', 1)[-1]))
            roots.append(root)
            _set_parm(node, 'primpath{}'.format(index), root)
            _set_parm(node, 'filepath{}'.format(index), layer)
            # only the blank option reads filerefprimpath; automaticPrim brings the whole kit instead
            _set_parm(node, 'filerefprim{}'.format(index), '')
            _set_parm(node, 'filerefprimpath{}'.format(index), prim_path)
        return node, roots

    def _build_lop_scatter_instances_chain(self, net_pwd, prototype_node,
                                           safe_name, proto_pattern,
                                           retime_range=None, pack_models=None,
                                           pack_file='', grid_override=None,
                                           neutral_names=False):
        """*neutral_names* marks a batch (a merged scatter), the same way
        :meth:`_build_lop_instance_chain` uses it: nothing is named after
        whichever member was selected first, so every node is left for Houdini to
        name and each prim is derived from the node's own assigned name. A batch
        also never carries a pack — the merged loader peels those — which is why
        the pack scope is not consulted at all. Off for a single asset, whose
        node and prim names stay derived from *safe_name* (byte-identical)."""
        usd_name = _usd_safe_name(safe_name)
        # a kit's prototypes are its per-model components; the assembly would ride the whole city onto every point
        pack_scope = ('' if neutral_names
                      else self._pack_prototypes_scope(prototype_node, proto_pattern))
        measure_path = ''
        source_node = prototype_node
        if pack_scope:
            chosen = self._pack_proto_paths(
                prototype_node, pack_scope, pack_models)
            source_node, roots = self._root_pack_prototypes(
                net_pwd, usd_name, prototype_node, chosen, pack_file)
            # no roots = unbaked kit, keep the old behaviour; no chosen = a real "none", scatter nothing
            if roots or not chosen:
                proto_pattern = ' '.join(roots)
                # components bake at the origin, so the scope bounds the largest model, not the city
                measure_path = pack_scope

        surface = net_pwd.createNode(
            'sopcreate',
            None if neutral_names else usd_name + '_scatter_surface')
        # A batch PINS the surface prim rather than riding /$OS: the hide pattern
        # below is a literal, so a renamed node moved the prim out from under it and
        # the demo grid came back visible as a ground plane (measured). Every
        # pattern below is read from this one string, so none of them can drift.
        surface_prim = ('/{}'.format(surface.name()) if not neutral_names
                        else _free_batch_prim_path(surface, prototype_node))
        if neutral_names:
            _set_parm(surface, 'enable_pathprefix', 1)
            _set_parm(surface, 'pathprefix', surface_prim)
        create = surface.node('sopnet/create')
        if create is None:
            raise RuntimeError('Scatter surface SOP network is unavailable.')
        output = create.node('output0') or create.createNode('output', 'output0')
        if grid_override is not None:
            # a batch measured each member before the merge — measuring the
            # combined node would inflate the grid for off-origin bakes
            grid_size, grid_npts = grid_override
        else:
            grid_size, grid_npts = _instance_scatter_grid(
                prototype_node, retime_range[0] if retime_range else None,
                prim_path=measure_path)
        grid = create.createNode('grid', 'scatter_surface')
        _set_parm(grid, 'orient', 'zx')
        _set_parm(grid, 'sizex', grid_size)
        _set_parm(grid, 'sizey', grid_size)
        output.setInput(0, grid)
        create.layoutChildren()

        # scatterinstances has no `hidesourceprims`, so its demo grid drew as a ground plane the copies sank into
        hide_surface = net_pwd.createNode(
            'configureprimitive',
            None if neutral_names else usd_name + '_hide_scatter_surface')
        hide_surface.setInput(0, surface)
        _set_parm(hide_surface, 'primpattern', surface_prim)
        _set_parm(hide_surface, 'setvisibility', 1)
        _set_parm(hide_surface, 'visibility', 'invisible')

        scatter = net_pwd.createNode(
            'scatterinstances',
            None if neutral_names else usd_name + '_scatter_instances')
        scatter.setInput(0, hide_surface)
        scatter.setInput(1, source_node)
        _set_parm(scatter, 'primpath',
                  # a generic name, so checked free of the composed stage like the
                  # batch instancer's prim: this node REMOVES its matched prototype
                  # sources (though the parm label says "invisible"), which is the
                  # one thing keeping a colliding member root off the readback
                  _free_batch_prim_path(scatter, prototype_node)
                  if neutral_names
                  else '/{}'.format(_usd_safe_name(scatter.name())))
        # Immediate mode authors a standard PointInstancer for every Hydra renderer.
        _set_parm(scatter, 'executionmode', 1)
        _set_parm(scatter, 'scattertargetgeometry',
                  '{}/*'.format(surface_prim))
        _set_parm(scatter, 'scattercount', grid_npts)
        _set_parm(scatter, 'addprototypesfromsecondinput', 1)
        _set_parm(scatter, 'protopattern', proto_pattern)
        _set_parm(scatter, 'hideprotosourceprims', 1)
        return scatter

    def _build_instance_chain(self, parent, source_node, out_main,
                              asset_type, all_new_sops,
                              retime_intr='', frame_range=None,
                              resolved_path='', own_container=True,
                              measure_range=None):
        """Build the demo grid + scatter + per-point wrangle + copytopoints
        chain alongside the source's existing chain. All nodes are
        siblings of ``source_node`` inside ``parent`` (the geo container).

        *retime_intr* selects the animated-source path. ``instancefile`` (a
        ``.bgeo``/``.bgeo.sc``/``.rs`` SEQUENCE) drops copytopoints: the scattered
        points stay bare and each loads its own offset frame through
        ``s@instancefile``, resolved per point by the renderer. ``index`` (a
        ``.abc`` SEQUENCE) and ``abcframe`` (a single animated ``.abc`` archive)
        both keep copytopoints and offset a packed-copy intrinsic per copy — the
        Packed Disk Sequence ``index`` (frames) or the AlembicRef ``abcframe``
        (seconds). Offset 0 = lockstep (the default). *resolved_path* is the
        sequence's ``$F`` path template.

        Library-agnostic — works for atlas (HDA-emitted ``i@index``),
        plant (``i@class`` from the plant chain's connectivity), and
        model (uses ``i@class`` / ``i@name`` if pre-classified, else
        falls back to ``i@variant=0`` whole-asset scatter).

        Display + render flags move from ``out_main`` to a new
        ``OUT_<safe>_instances`` null at the end of the chain.
        """
        safe_name = source_node.name()

        # Default points source — XZ grid sized to the asset's footprint
        # a lone animated .abc carries no sequence frame_range, only measure_range
        _meas = measure_range or frame_range
        grid_size, grid_npts = _instance_scatter_grid(
            out_main, _meas[0] if _meas else None)
        grid    = parent.createNode('grid', 'scatter_grid')
        normal  = parent.createNode('normal', 'normal1')
        scatter = parent.createNode('scatter', 'scatter_default_points')
        try:
            grid.parm('orient').set('zx')
            grid.parm('sizex').set(grid_size); grid.parm('sizey').set(grid_size)
            grid.parm('rows').set(2);    grid.parm('cols').set(2)
        except Exception:
            pass
        # Normal SOP: emit @N on points (so the demo grid carries normals
        # for the wrangle's @N-based orientation), weighted by face area.
        try:
            normal.parm('type').set(0)     # Points
            normal.parm('method').set(2)   # By Face Area
        except Exception:
            pass
        normal.setInput(0, grid)
        scatter.setInput(0, normal)
        _set_parm(scatter, 'npts', grid_npts)

        # Placeholder for the user's own points
        om_user = parent.createNode('object_merge', 'WIRE_USER_POINTS_HERE')

        # Switch
        sw = parent.createNode('switch', 'switch_points_source')
        sw.setInput(0, scatter)
        sw.setInput(1, om_user)

        # ── Source-side variant normalisation ──
        # Cook out_main to peek attribs. If neither index/class/name is
        # present, decide based on asset_type whether to insert
        # connectivity (atlas/plant) or skip it (model → variant=0).
        force_single = False
        try:
            out_main.cook(force=False)
            geo = out_main.geometry()
            has_idx_or_class = (geo.findPrimAttrib('index') is not None
                                or geo.findPrimAttrib('class') is not None)
            has_name = geo.findPrimAttrib('name') is not None
            # Multi-piece models: variation kits scatter per piece, assemblies
            # (a building's named parts) stay whole — same heuristic/prompt as
            # the LOP path. Atlas/plant pieces are always individual variants.
            if asset_type == 'model' and (has_idx_or_class or has_name):
                pieces = []
                for attr in ('index', 'class', 'name'):
                    a = geo.findPrimAttrib(attr)
                    if a is not None:
                        pieces = sorted(set(pr.attribValue(a)
                                            for pr in geo.prims()))
                        break
                if len(pieces) > 1:
                    force_single = not self._decide_scatter_pieces(
                        safe_name, pieces)
        except Exception:
            has_idx_or_class = False
            has_name = False

        upstream = out_main
        new_sources = []
        if not has_idx_or_class and not has_name and asset_type != 'model':
            # atlas / plant edge case — neither attribute present.
            # Connectivity gives `class` per connected component which the
            # normaliser then aliases to variant.
            conn = parent.createNode('connectivity', 'connectivity_for_pieces')
            _set_parm(conn, 'connecttype', 1)  # Primitive
            conn.setInput(0, upstream)
            upstream = conn
            new_sources.append(conn)

        normalize = parent.createNode('attribwrangle',
                                      'attribwrangle_normalize_variant')
        normalize.parm('class').set(0)            # Detail wrangle
        normalize.parm('snippet').set(
            _NORMALIZE_SINGLE_VEX if force_single else _NORMALIZE_VARIANT_VEX)
        normalize.setInput(0, upstream)
        new_sources.append(normalize)

        # Wrangle: build folder hierarchy, set the snippet, wire inputs.
        # Both copytopoints and the wrangle read from `normalize`.
        pw = parent.createNode('attribwrangle', 'attribwrangle_scatter_attribs')
        pw.parm('class').set(2)                   # Point
        pw.setInput(0, sw)
        pw.setInput(1, normalize)
        _add_instance_wrangle_parms(pw)
        pw.parm('snippet').set(_INSTANCE_VEX)

        # Wind animation wrangle — reads v@__axis_v + p@orient from pw,
        # applies noise-driven directional sway + curlnoise evolution.
        # Both amps default to 0 → visual no-op until the user dials them.
        ww = parent.createNode('attribwrangle', 'attribwrangle_wind')
        ww.parm('class').set(2)                   # Point
        ww.setInput(0, pw)
        _add_wind_wrangle_parms(ww)
        ww.parm('snippet').set(_WIND_VEX)
        # bypassed by default: @Time makes the chain time-dependent even at amp 0
        ww.bypass(True)

        tail_nodes = []
        if retime_intr == 'instancefile':
            # A .bgeo/.bgeo.sc/.rs SEQUENCE: no copytopoints. Each scattered point
            # loads its own frame of the sequence through s@instancefile, staying a
            # bare point instead of a packed copy — render-light, and each renderer
            # resolves the file per point. The orient/pscale from pw ride along (all
            # renderers honour the instance transform attribs). A Packed Disk
            # Sequence is a single packed prim, so there are no pieces to pick —
            # normalize's `variant` is always 0 here (whole-cache instances only).
            # instancefile references the RAW file, so the source chain's xform
            # never reaches it — fold that uniform scale into the instance pscale
            # instead (all renderers honour pscale on instancefile points). Without
            # this an .abc sequence, imported at 0.01 cm->m, renders 100x too big.
            xf = next((n for n in all_new_sops if n is not None
                       and n.type().name() == 'xform'), None)
            if xf is not None:
                with contextlib.suppress(Exception):
                    pscale_size = pw.parm('pscale_size')
                    pscale_size.set(pscale_size.eval() * xf.parm('scale').eval())
            if any(n is not None and n.type().name() == 'matchsize'
                   for n in all_new_sops):
                self._note('{}: matchsize is not applied to instancefile sequences — '
                           'instances use the raw cache size'.format(safe_name))

            inf = parent.createNode('attribwrangle', 'attribwrangle_instancefile')
            inf.parm('class').set(2)   # point
            inf.setInput(0, ww)
            _add_instancefile_wrangle_parms(inf)
            with contextlib.suppress(Exception):
                inf.parm('scene_start').setExpression('$FSTART', hou.exprLanguage.Hscript)
            frames = frame_range or list(hou.playbar.playbackRange())
            inf.parm('start_frame').set(int(frames[0]))   # default = sequence first frame
            # .replace, not .format: the snippet's if/else bodies contain literal { }.
            inf.parm('snippet').set(_INSTANCE_INSTANCEFILE_VEX
                                    .replace('{start}', str(int(frames[0])))
                                    .replace('{end}', str(int(frames[1]))))
            inf.parm('seq_pattern').set(_seq_printf_pattern(resolved_path))
            mpath, mcount = _instance_material_path(parent, all_new_sops)
            if mpath:
                inf.parm('material_path').set(mpath)
                # Octane ignores s@shop_materialpath on instancefile points — it uses
                # the object material. Set it too (safe for Karma/Redshift) when this
                # is a SoulAssetLib-owned container, not the user's active geo.
                if own_container:
                    with contextlib.suppress(Exception):
                        parent.parm('shop_materialpath').set(mpath)
                if mcount > 1:
                    self._note('{}: multi-material sequence — instancefile applies the '
                               'primary material to every copy; per-part materials are '
                               'not carried'.format(safe_name))
            tail = inf
            tail_nodes = [inf]
        else:
            # copytopoints — set useidattrib BEFORE idattrib so the latter is editable
            ctp = parent.createNode('copytopoints', 'copytopoints')
            ctp.setInput(0, normalize)
            ctp.setInput(1, ww)
            try:
                ctp.parm('useidattrib').set(1)
                ctp.parm('idattrib').set('variant')
                # pack=0 for an animated packed source: re-packing (pack=1) nests the
                # AlembicRef/PackedPrim and hides its frame intrinsic. Already-packed
                # copies stay lightweight either way.
                ctp.parm('pack').set(0 if retime_intr else 1)
            except Exception:
                pass

            tail = ctp
            tof = None
            tail_nodes = [ctp]
            if retime_intr:   # 'index' (.abc sequence) or 'abcframe' (single .abc)
                tof = parent.createNode('attribwrangle', 'attribwrangle_time_offset')
                tof.parm('class').set(1)   # primitive — per packed copy
                tof.setInput(0, ctp)
                _add_time_offset_wrangle_parms(tof)
                with contextlib.suppress(Exception):
                    tof.parm('scene_start').setExpression('$FSTART', hou.exprLanguage.Hscript)
                if retime_intr == 'index':
                    # .abc SEQUENCE (Packed Disk Sequence): retime the 0-based `index`
                    # intrinsic with the same logic as the bare-points path.
                    frames = frame_range or list(hou.playbar.playbackRange())
                    tof.parm('start_frame').set(int(frames[0]))
                    tof.parm('snippet').set(_INSTANCE_INDEX_OFFSET_VEX
                                            .replace('{start}', str(int(frames[0])))
                                            .replace('{end}', str(int(frames[1]))))
                else:
                    # Single .abc: abcframe is the archive's TIME (seconds), read from
                    # the .abc itself (timeline-independent). Bake the archive's first
                    # frame so the user-facing Start Frame (frames) converts to time.
                    arc_start, span = _abc_time_range(source_node, resolved_path)
                    if span <= 0.0:
                        frames = frame_range or list(hou.playbar.playbackRange())
                        rmin, rmax = _retime_clamp_range(normalize, 'abcframe', frames)
                        arc_start, span = rmin, max(0.0, rmax - rmin)
                    arc_start_frame = int(round(arc_start * hou.fps()))
                    tof.parm('start_frame').set(arc_start_frame)
                    tof.parm('snippet').set(_INSTANCE_TIME_OFFSET_VEX
                                            .replace('{arc_start}', repr(float(arc_start)))
                                            .replace('{span}', repr(float(span)))
                                            .replace('{arc_start_frame}', str(arc_start_frame)))
                # left ACTIVE (unlike the wind wrangle): the source is already
                # time-dependent, so there's nothing to gate — Offset 0 = lockstep,
                # and dialing Offset spreads the copies with no dive-in un-bypass.
                tail = tof
                tail_nodes = [ctp, tof]

                # copytopoints drops point attribs not named in "Attributes from Target".
                try:
                    ctp.parm('targetattribs').set(1)
                    ctp.parm('useapply1').set(1)
                    ctp.parm('applyto1').set(0)      # points
                    ctp.parm('applymethod1').set(0)  # copy
                    ctp.parm('applyattribs1').set(
                        '`chs("../{}/offset_attrib")`'.format(tof.name()))
                except Exception:
                    pass

        # Final terminal — move D/R from the existing OUT to the new one
        out_inst = parent.createNode('null', 'OUT_{}_instances'.format(safe_name))
        out_inst.setInput(0, tail)
        try:
            out_main.setDisplayFlag(False)
            out_main.setRenderFlag(False)
            out_inst.setDisplayFlag(True)
            out_inst.setRenderFlag(True)
        except Exception:
            pass

        all_new_sops.extend(
            [grid, normal, scatter, om_user, sw] + new_sources
            + [pw, ww] + tail_nodes + [out_inst]
        )

    def _sop_pieces(self, geo_sopcreate):
        """Unique piece ids in a sopcreate LOP's SOP output ([] = unknown).

        Mirrors _NORMALIZE_VARIANT_VEX's piece detection: index/class beat
        name. Values are ints (index/class) or strings (name).
        """
        if geo_sopcreate is None:
            return []
        try:
            create = geo_sopcreate.node('sopnet/create')
            if create is None:
                return []
            out0 = create.node('output0')
            src = out0.inputs()[0] if out0 is not None and out0.inputs() else None
            if src is None:
                # fresh sopcreates terminate in a display-flagged OUT_* null;
                # output0 is only wired once the instance chain inserts its
                # normalize wrangle (same chain-end lookup as that insertion)
                for child in create.children():
                    if (child.type().name() == 'null'
                            and child.name().startswith('OUT_')):
                        src = child
                        break
            if src is None:
                src = create.displayNode()
            geo = src.geometry() if src is not None else None
            if geo is None:
                return []
            for attr in ('index', 'class', 'name'):
                a = geo.findPrimAttrib(attr)
                if a is not None:
                    return sorted(set(pr.attribValue(a) for pr in geo.prims()))
        except Exception:
            pass
        return []

    @staticmethod
    def _pieces_look_like_variants(pieces):
        """True when multiple pieces read as ONE asset's interchangeable
        variations rather than an assembly's parts.

        Int ids (index/class attribs) are deliberate piece indexing → variants.
        String names must share a single stem and differ only by a trailing
        number (Quixel kits: Aset_..._00_LOD0 … _05_LOD0); differently-named
        parts (wall_A/roof/door) read as one building → NOT variants.
        """
        if len(pieces) < 2:
            return False
        stems = set()
        for n in pieces:
            if isinstance(n, int):
                return True
            n = str(n)
            if '/' in n:
                # hierarchical name = the source carried grouping structure —
                # an assembly signal, and sopcreate authors it as NESTED prims
                # a flat /{root}/* prototype pattern cannot target
                return False
            n = re.sub(r'_LOD\d+$', '', n, flags=re.IGNORECASE)
            m = re.match(r'^(.*?)[_\-]?\d+$', n)
            if not m:
                return False
            stems.add(m.group(1))
        return len(stems) == 1

    def set_ask_scatter_pieces(self, value: bool) -> None:
        self._ask_scatter_pieces = bool(value)

    def set_default_instance_method(self, value: str) -> None:
        self._default_instance_method = (
            value if value in INSTANCE_METHOD_VALUES
            else DEFAULT_INSTANCE_METHOD)

    def set_instancing_sop_mode(self, value: str) -> None:
        """'internal' | 'external' — where a LOP Create Instances chain builds the
        SOP network that scatters its instance points. The two differ in where the
        network lives, not in what it can carry: only a SOP-fed instancer authors
        the per-instance primvars a shader can read, and neither stage-fed mode does."""
        self._instancing_sop_mode = (
            value if value in SOP_MODE_VALUES
            else DEFAULT_SOP_MODE)

    def _decide_scatter_pieces(self, asset_label, pieces):
        """True → scatter pieces as individual variants; False → keep the
        asset whole per instance. Heuristic-driven, overridable by the
        Ask Multi-Piece Scatter pref's prompt."""
        scatter_pieces = self._pieces_look_like_variants(pieces)
        if len(pieces) > 1 and self._ask_scatter_pieces and hou.isUIAvailable():
            choice = hou.ui.displayMessage(
                '{} contains {} named pieces.\n\n'
                'Scatter them as individual variants, or keep the '
                'asset whole per instance?'.format(asset_label, len(pieces)),
                buttons=('Individual Pieces', 'One Object'),
                default_choice=0 if scatter_pieces else 1,
                title='Create Instances')
            scatter_pieces = (choice == 0)
        return scatter_pieces

    def _build_instance_points_net(self, net_pwd, inst, safe_name, geo_tail_node,
                                   geo_sopcreate, n_variants,
                                   force_single_variant, grid_override,
                                   measure_prim_path, retime_range,
                                   neutral_names):
        """The scatter-points SOP network every SOP-fed instancing route shares:
        the per-point ``variant``/``orient``/``pscale`` a shader reads back as
        per-instance primvars. *inst* is the LOP that will read it, and decides
        where the network lives — a LOP keeps its internal SOPs as direct
        children, a separate ``sopcreate`` nests them under ``sopnet/create``.

        Returns ``(output0, hide_pts)``. *hide_pts* is None in the internal mode
        and otherwise the ``configureprimitive`` the caller wires into input 0.
        """
        # --- Add normalize_variant wrangle to the geo sopcreate ---
        normalize_wrangle = None
        if geo_sopcreate is not None:
            geo_create = geo_sopcreate.node('sopnet/create')
            if geo_create is not None:
                existing = geo_create.node('attribwrangle_normalize_variant')
                if existing is not None:
                    normalize_wrangle = existing
                else:
                    out0 = geo_create.node('output0')
                    if out0 is None:
                        out0 = geo_create.createNode('output', 'output0')
                    chain_end = None
                    for child in geo_create.children():
                        try:
                            if (child.type().name() == 'null'
                                    and child.name().startswith('OUT_')):
                                chain_end = child
                                break
                        except Exception:
                            pass
                    if chain_end is None:
                        conns = out0.inputConnectors()[0]
                        if conns:
                            chain_end = conns[0].inputNode()
                    nw = geo_create.createNode('attribwrangle',
                                               'attribwrangle_normalize_variant')
                    nw.parm('class').set(0)
                    # force_single_variant: multi-piece asset deliberately kept
                    # whole — variant stays 0 on every prim so all points match
                    # the single root prototype
                    nw.parm('snippet').set(
                        _NORMALIZE_SINGLE_VEX if force_single_variant
                        else _NORMALIZE_VARIANT_VEX)
                    if chain_end is not None:
                        nw.setInput(0, chain_end)
                    try:
                        nw.setDisplayFlag(True)
                        nw.setRenderFlag(True)
                    except hou.Error:
                        pass
                    out0.setInput(0, nw)
                    normalize_wrangle = nw
                    geo_create.layoutChildren()

        # --- the scatter source points: a SOP network, inside the instancer or beside it ---
        # grid_override (merged crowd): the widest member's footprint, measured
        # per-asset before the merge — measuring the merge node would inflate
        # the grid for off-origin bakes.
        if grid_override is not None:
            grid_size, grid_npts = grid_override
        else:
            grid_size, grid_npts = _instance_scatter_grid(
                geo_tail_node, retime_range[0] if retime_range else None,
                prim_path=measure_prim_path)

        # Both modes hand the instancer SOP points, and only a SOP-fed instancer
        # authors the per-instance primvars a shader can read — taking the points
        # from the first input's stage authors none at all, whatever the Point
        # Attributes to Copy pattern says. So the network below is identical
        # either way and only its host changes: a LOP keeps its internal SOPs as
        # direct children, while a sopcreate nests them under sopnet/create.
        internal = self._instancing_sop_mode == INTERNAL
        output0 = None
        hide_pts = None
        if internal:
            create = inst
        else:
            sc_pts = net_pwd.createNode('sopcreate',
                                        None if neutral_names else safe_name + '_src_pts')
            create = sc_pts.node('sopnet/create')
            # Pin the authored prim path rather than letting it ride the /$OS
            # default (KNOWN_ISSUES -> LOP builders must pin). The hide pattern
            # below is a literal, so a renamed node must not be able to move the
            # prim out from under it — authored and consumed from this one string.
            # _usd_safe_name, never raw safe_name: `safe_name` is node-safe only,
            # and pathprefix passes through makeValidPrimPath, which MANGLES a
            # leading digit — a raw pattern would then name a prim that does not
            # exist and the points would stay visible (KNOWN_ISSUES -> Path
            # Resolution, the 2K Metal case). Every other prim-path site wraps it
            # the same way.
            #
            # A batch derives the path from the node's own assigned name instead:
            # neutral (no asset name) and unique per drop, because each drop gets
            # its own node counter — and checked against the composed stage, since
            # that generic name can already be a member's root (see
            # _free_batch_prim_path). Both the path above and the hide pattern
            # below are written from this one string, so nothing here can drift
            # from what the instancer is told to read.
            src_prim = (_free_batch_prim_path(sc_pts, geo_tail_node)
                        if neutral_names
                        else '/{}_src_pts'.format(_usd_safe_name(safe_name)))
            _set_parm(sc_pts, 'enable_pathprefix', 1)
            _set_parm(sc_pts, 'pathprefix', src_prim)
            # The sopcreate stays wired into the instancer so it has a consumer —
            # a floating node is what a "delete unused nodes" pass removes, which
            # would strand `pointsoppath` and author zero instances in silence.
            # Being wired means its points pass through (a LOP's output is its
            # input plus its edits), and a Points prim carrying `widths` draws as
            # one sphere per point, so hide them explicitly — the same shape the
            # native scatter route uses.
            hide_pts = net_pwd.createNode(
                'configureprimitive',
                None if neutral_names else safe_name + '_hide_src_pts')
            hide_pts.setInput(0, sc_pts)
            _set_parm(hide_pts, 'primpattern', src_prim)
            _set_parm(hide_pts, 'setvisibility', 1)
            _set_parm(hide_pts, 'visibility', 'invisible')

        if create is not None:
            output0 = create.node('output0')
            if output0 is None:
                output0 = create.node('output')
            if output0 is None:
                output0 = create.createNode('output', 'output0')
            if internal:
                # a LOP's internal SOP source is chosen by display flag, and a net
                # with nothing flagged authors zero instances without an error
                output0.setDisplayFlag(True)

            grid = create.createNode('grid', 'scatter_grid')
            try:
                grid.parm('sizex').set(grid_size); grid.parm('sizey').set(grid_size)
                grid.parm('rows').set(2);    grid.parm('cols').set(2)
            except Exception:
                pass

            normal = create.createNode('normal', 'normal1')
            try:
                normal.parm('type').set(0)
                normal.parm('method').set(2)
            except Exception:
                pass
            normal.setInput(0, grid)

            scatter = create.createNode('scatter',
                                        'scatter_default_points')
            scatter.setInput(0, normal)
            _set_parm(scatter, 'npts', grid_npts)

            om_user = create.createNode('object_merge',
                                        'WIRE_USER_POINTS_HERE')

            sw = create.createNode('switch', 'switch_points_source')
            sw.setInput(0, scatter)
            sw.setInput(1, om_user)

            pw = create.createNode('attribwrangle',
                                   'attribwrangle_scatter_attribs')
            pw.parm('class').set(2)
            pw.setInput(0, sw)

            if normalize_wrangle is not None:
                om_src = create.createNode('object_merge', 'object_merge1')
                om_src.parm('objpath1').set(
                    om_src.relativePathTo(normalize_wrangle))
                pw.setInput(1, om_src)

            _add_instance_wrangle_parms(pw)
            if n_variants > 0:
                _set_parm(pw, 'piece_count_override', n_variants)
            pw.parm('snippet').set(_INSTANCE_VEX)

            ww = create.createNode('attribwrangle', 'attribwrangle_wind')
            ww.parm('class').set(2)
            ww.setInput(0, pw)
            _add_wind_wrangle_parms(ww)
            ww.parm('snippet').set(_WIND_VEX)
            # bypassed by default: @Time makes the chain time-dependent even at amp 0
            ww.bypass(True)

            enum = create.createNode('enumerate', 'enumerate1')
            _set_parm(enum, 'grouptype', 1)
            enum.setInput(0, ww)

            output0.setInput(0, enum)
            create.layoutChildren()

        return output0, hide_pts


    def _build_lop_instance_chain(self, net_pwd, geo_tail_node,
                                   safe_name, geo_sopcreate=None,
                                   proto_include_pattern=None,
                                   n_variants=0,
                                   force_single_variant=False,
                                   retime_range=None,
                                   measure_prim_path='',
                                   grid_override=None,
                                   neutral_names=False):
        """Build a LOP PointInstancer chain after *geo_tail_node*.

        Creates a scatter-points SOP network (variant/orient/pscale) and an
        ``instancer``/``copytopoints`` driven by ``i@variant``. Where that network
        lives — inside the instancer, or in a separate ``sopcreate`` beside it —
        follows ``_instancing_sop_mode``. Either way the instancer reads it as SOP
        points, because a stage-fed instancer authors no per-instance primvars for
        a shader to read.

        ``neutral_names`` marks a batch (a merged crowd): the chain is many
        assets, so naming its parts after whichever member was selected first
        says nothing. Every node the chain creates is then left for Houdini to
        name (``instancer1``, ``sopcreate1``, ...) and its prim path is derived
        from that assigned node name, exactly as the collection's authored name
        follows its node name. The per-node counter is what keeps those paths
        distinct between drops. Off for a single asset, whose node and prim names
        stay derived from ``safe_name`` — byte-identical to before.

        When *geo_sopcreate* is provided (the sopcreate LOP holding the
        source geometry), a ``normalize_variant`` wrangle is inserted
        inside it and an object_merge in the scatter network references
        it as input 1 — matching the SOP ``_build_instance_chain`` pattern
        where ``_INSTANCE_VEX`` reads ``nuniqueval(1, ...)`` from the
        source geometry.

        All versions use ``onlycopyprotoprims=0`` (the long-shipped pre-H22
        configuration): it copies the whole second-input stage, so sibling
        ``/materials`` bindings survive for non-self-contained chains. On
        H22's ``copytopoints`` this additionally requires restoring
        ``protoareadestprim`` to `` `@protoprimpath` `` — H22 changed its
        default to `` `@protoprimname` `` (leaf names), which contradicts
        off-mode's path-preserving copies and makes every prototype
        relationship target a null prim (SideFX bug — KNOWN_ISSUES →
        Houdini Limitations).

        Returns the ``instancer`` node (new tail of the chain).
        """
        internal = self._instancing_sop_mode == INTERNAL
        inst = net_pwd.createNode('instancer',
                                  None if neutral_names else safe_name + '_instancer')
        output0, hide_pts = self._build_instance_points_net(
            net_pwd, inst, safe_name, geo_tail_node, geo_sopcreate, n_variants,
            force_single_variant, grid_override, measure_prim_path,
            retime_range, neutral_names)

        # --- collection + instancer (one wiring across all versions) ---
        # None means "no pattern given"; '' is an explicit empty pick and stays empty
        proto_pattern = ('/{}/*'.format(safe_name) if proto_include_pattern is None
                         else proto_include_pattern)
        if neutral_names:
            # a merged crowd is many assets, so neither the node nor the collection
            # is named after whichever one was selected first. The collection NAME
            # is authored into the stage (and is what `protopattern` resolves), so
            # it follows the node name — which Houdini keeps unique.
            coll = net_pwd.createNode('collection')
            coll_name = coll.name()
        else:
            # The collection NAME is authored into USD at /collections as a
            # collection token, and a token may not start with a digit — a raw
            # safe_name made `2K_Metal_Collection` an ill-formed SdfPath, so the
            # pattern resolved to nothing and the instancer authored NO prototypes
            # ("Invalid collection path", every instance skipped). Same wrap as
            # every prim-path site. No change for names already prim-safe.
            coll_name = _usd_safe_name(safe_name) + '_Collection'
            coll = net_pwd.createNode('collection',
                                      safe_name + '_collection')
        coll.setInput(0, geo_tail_node)
        try:
            p = coll.parm('collectionname1')
            if p is not None:
                p.set(coll_name)
            p = coll.parm('includepattern1')
            if p is not None:
                p.set(proto_pattern)
            p = coll.parm('primpath1')
            if p is not None:
                p.set('/collections')
        except Exception:
            pass

        if hide_pts is not None:
            inst.setInput(0, hide_pts)
        inst.setInput(1, coll)
        try:
            # Pin the instancer's own prim path too (KNOWN_ISSUES -> LOP builders
            # must pin). Riding /$OS hands USD a path Houdini has to rewrite for a
            # digit-leading name ("Fixed invalid USD path"), after which the parm
            # no longer names the prim it authored. Identical for names already
            # prim-safe. A batch derives it from the node's assigned name — checked
            # free of the composed stage, so it cannot land on a member's root —
            # so the node and the prim it authors always agree.
            p = inst.parm('primpath')
            if p is not None:
                p.set(_free_batch_prim_path(inst, geo_tail_node) if neutral_names
                      else '/{}_instancer'.format(_usd_safe_name(safe_name)))
            p = inst.parm('transformsourcemode')
            if p is not None:
                p.set('intsop' if internal else 'extsop')
            if not internal:
                p = inst.parm('pointsoppath')
                if p is not None and output0 is not None:
                    p.set(inst.relativePathTo(output0))
            p = inst.parm('protoindexsrc')
            if p is not None:
                p.set('indexattr')
            p = inst.parm('indexattr')
            if p is not None:
                p.set('variant')
            p = inst.parm('protopattern')
            if p is not None:
                p.set('%{}'.format(coll_name))
            # off copies the WHOLE second-input stage — materials ride along,
            # so non-self-contained chains keep their bindings
            p = inst.parm('onlycopyprotoprims')
            if p is not None:
                p.set(0)
            # H22 changed this default to `@protoprimname` (leaf names), which
            # contradicts off-mode's path-preserving copies — every relationship
            # target lands on a null prim. Restore the pre-H22 full-path default;
            # pinned by test_lop_instance_chain.py against future H22 builds.
            if inst.type().name() == 'copytopoints':
                p = inst.parm('protoareadestprim')
                if p is not None:
                    p.set('`@protoprimpath`')
        except Exception:
            pass

        if retime_range:
            inst = self._add_instance_retime(net_pwd, inst, safe_name, retime_range,
                                             neutral=neutral_names)
        return inst

    @staticmethod
    def _expand_prototype_pattern(node, pattern):
        """The concrete prim paths *pattern* names, resolved against *node*'s
        stage — enough of USD's pattern syntax to cover the shapes SoulAssetLib mints:
        explicit paths, and ``*`` segments (``/proto/*/*``). A token that matches
        nothing is handed back untouched, for the node itself to interpret."""
        try:
            stage = node.stage()
        except Exception:
            return pattern.split()
        paths = []
        for token in pattern.split():
            if '*' not in token and '?' not in token:
                paths.append(token)
                continue
            try:
                current = [stage.GetPseudoRoot()]
                for segment in [s for s in token.split('/') if s]:
                    current = [child
                               for prim in current
                               for child in prim.GetChildren()
                               if fnmatch.fnmatchcase(child.GetName(), segment)]
                    if not current:
                        break
            except Exception:
                current = []
            paths.extend([str(p.GetPath()) for p in current] or [token])
        return paths

    @staticmethod
    def _stage_authored_layers(stage):
        """Identifiers of the layers THIS stage authors into — its root layer and
        that layer's sublayers, transitively. A prim with a spec in one of these
        exists on the stage itself (a LOP's output is an anonymous sublayer of its
        network's root); a prim whose specs are only in a referenced file's layers
        lives inside that reference's arc."""
        from pxr import Sdf
        seen, pending = set(), [stage.GetRootLayer()]
        while pending and len(seen) < 64:
            layer = pending.pop()
            if layer is None or layer.identifier in seen:
                continue
            seen.add(layer.identifier)
            pending.extend(Sdf.Layer.FindOrOpen(p) for p in layer.subLayerPaths
                           if p not in seen)
        return seen

    def _referenceable_prototypes(self, net_pwd, usd_name, node, pattern,
                                  pack_file=''):
        """``(source_node, pattern)`` whose every prototype the PointInstancer
        LOP can actually reference. ``(None, pattern)`` when it cannot.

        The node REFERENCES each matched prototype, and USD refuses to reference a
        prim that exists only inside another composition arc — the target is
        authored, but the stand-in never resolves ("embedded in a composition
        arc"), and the copies render nothing at all. That is every ``/<root>/<child>``
        of a referenced or sublayered asset, so a multi-piece kit's pieces and a
        pack's models both land here. Stage-root prims, and prims a LOP authored
        itself (``explorevariants``), are fine as they are.

        The fix is the one the native scatter route already uses: re-root the lot
        through one ``reference`` whose entries point at the prototype's own FILE,
        the same external arc a single-model gallery card lands. A live, unbaked
        asset has only anonymous layers, resolves no entries, and reports None so
        the caller can fall back rather than author dead prototypes.
        """
        paths = self._expand_prototype_pattern(node, pattern)
        try:
            stage = node.stage()
        except Exception:
            return node, pattern
        if not paths or stage is None:
            return node, pattern
        layers = self._stage_authored_layers(stage)

        def referenceable(path):
            prim = stage.GetPrimAtPath(path)
            return (prim is not None and prim.IsValid()
                    and any(spec.layer.identifier in layers
                            for spec in prim.GetPrimStack()))

        if all(referenceable(p) for p in paths):
            return node, pattern
        source, roots = self._root_pack_prototypes(
            net_pwd, usd_name, node, paths, pack_file)
        if not roots:
            return None, pattern
        return source, ' '.join(roots)

    def _build_lop_point_instancer_chain(self, net_pwd, geo_tail_node,
                                         safe_name, geo_sopcreate=None,
                                         proto_include_pattern=None,
                                         n_variants=0,
                                         force_single_variant=False,
                                         retime_range=None,
                                         measure_prim_path='',
                                         grid_override=None,
                                         neutral_names=False,
                                         pack_file=''):
        """The same chain as :meth:`_build_lop_instance_chain`, driving H22's
        native ``pointinstancer`` LOP instead of ``copytopoints``.

        Same signature on purpose: the SOP points network underneath is
        byte-identical (both read it as SOP points so per-instance primvars
        exist), and only the node at the tail differs. What changes there:

        - **No Collection LOP.** ``pointinstancer`` takes the prototype prms as a
          ``protopattern`` directly, so there is no collection token to author
          and no ``%collection`` indirection for a swap's rename pass to miss.
        - **No ``protoareadestprim`` restore.** The H22 default (``
          `@protoprimname` ``) is self-consistent here because the node authors
          its own ``Prototypes`` stand-ins under ``@primpath``; the SideFX bug
          that forces the restore only bites ``copytopoints``' whole-stage copy.
        - **The prototypes live under a ``Prototypes`` scope the node creates**,
          not at the source paths, so the crowd readback matches on that scope.

        Returns the ``pointinstancer`` node (new tail of the chain).
        """
        internal = self._instancing_sop_mode == INTERNAL
        inst = net_pwd.createNode(
            'pointinstancer',
            None if neutral_names else safe_name + '_point_instancer')
        # None means "no pattern given"; '' is an explicit empty pick and stays empty
        proto_pattern = ('/{}/*'.format(safe_name) if proto_include_pattern is None
                         else proto_include_pattern)
        proto_source, proto_pattern = self._referenceable_prototypes(
            net_pwd, _usd_safe_name(safe_name), geo_tail_node, proto_pattern,
            pack_file)
        if proto_source is None:
            # nothing referenceable to instance — hand the drop to the classic
            # chain, which copies the whole second-input stage and needs no arc
            inst.destroy()
            self._note(
                '{}: Point Instancer needs a baked USD — the copies use '
                'Copy to Points'.format(safe_name))
            return self._build_lop_instance_chain(
                net_pwd, geo_tail_node, safe_name,
                geo_sopcreate=geo_sopcreate,
                proto_include_pattern=proto_include_pattern,
                n_variants=n_variants,
                force_single_variant=force_single_variant,
                retime_range=retime_range,
                measure_prim_path=measure_prim_path,
                grid_override=grid_override,
                neutral_names=neutral_names)
        # the points network measures `geo_tail_node`'s footprint, so it keeps the
        # ORIGINAL node; only the prototype input moves to the stand-ins
        output0, hide_pts = self._build_instance_points_net(
            net_pwd, inst, safe_name, geo_tail_node, geo_sopcreate, n_variants,
            force_single_variant, grid_override, measure_prim_path,
            retime_range, neutral_names)
        # Input 0's stage is what the node's output is built on, so the prototype
        # source goes there: a prototype's binding to a SIBLING scope
        # (`</materials/Foo>`) resolves against the output stage, and referencing
        # the prototype alone does not bring that scope across — the copies arrive
        # unshaded. `copytopoints` gets the same thing from its whole-second-input
        # copy. `hideprotosourceprims` keeps the borrowed source from drawing.
        if hide_pts is not None:
            inst.setInput(0, hide_pts)
        inst.setInput(1, proto_source)
        # A LOP keeps its internal SOPs as direct children, and reads the one
        # whose display flag is set; the external mode points at a sopcreate.
        _set_parm(inst, 'primpath',
                  _free_batch_prim_path(inst, proto_source) if neutral_names
                  else '/{}_point_instancer'.format(_usd_safe_name(safe_name)))
        _set_parm(inst, 'sopsourcemode', 'intsop' if internal else 'extsop')
        if not internal and output0 is not None:
            _set_parm(inst, 'soppath', inst.relativePathTo(output0))
        _set_parm(inst, 'protosourcemode', 'second')
        _set_parm(inst, 'protopattern', proto_pattern)
        # Author the stand-in from the prototype's FULL path, not its leaf name
        # (this node's default). The stand-ins land under `@primpath`/Prototypes,
        # so a leaf names two prototypes from different parents the same thing —
        # H22 then renames them `<leaf>2`, `<leaf>3`, and the stage stops saying
        # what the pattern promised. Same value `copytopoints` needs, for the same
        # reason. It MUST carry the backticks: without them the string is not
        # expanded and every target becomes an ill-formed SdfPath.
        _set_parm(inst, 'protoareadestprim', '`@protoprimpath`')
        _set_parm(inst, 'newprotoindexsrc', 'intattr')
        _set_parm(inst, 'newintattr', 'variant')
        _set_parm(inst, 'hideprotosourceprims', 1)
        if retime_range:
            inst = self._add_instance_retime(net_pwd, inst, safe_name, retime_range,
                                             neutral=neutral_names)
        return inst

    def _add_instance_retime(self, net_pwd, inst, safe_name, frame_range,
                             spans=None, scatter_wrangle=None, neutral=False):
        """Cache + ``retimeinstances`` so scattered copies play the animation at
        their own phase instead of in lockstep.

        The Cache LOP is NOT here to hold time samples — the prototype keeps its
        reference arc, so USD still resolves those from the baked file. It is a
        time-dependency BARRIER: an animated prototype makes the instancer report
        time-dependent, `retimeinstances` reads that as "the retiming itself
        varies per frame" and then builds one prototype per INSTANCE (plus a
        per-frame attribute bake) instead of one per distinct offset. Measured on
        1000 instances: 763 prototypes and 0.53s/frame without the cache, 4
        prototypes and no per-frame cost with it. Don't remove it, and don't
        switch Retime Method to Explicit Frame — that forces the same per-instance
        branch on its own.

        Offsets come from the timing-controls wrangle in the node's Internal SOP
        subnet (``sourcemode=0``). Distinct offsets multiply retimed prototypes.

        *spans* (merged crowd): one per prototype, in the instancer's readback
        order — each copy's offset spreads across its OWN asset's clip span, the
        merged snippet re-deriving the prototype from ``i@id`` exactly the way
        the scatter wrangle assigned it, live-linked through the ``*_ref`` spares.
        Timing Spread applies to the widest member and scales proportionally for
        shorter clips. Static members have no spread."""
        if spans and scatter_wrangle is None:
            raise RuntimeError(
                'merged-crowd retime: the scatter wrangle that carries the piece '
                'parameters could not be found on this chain, so the per-copy '
                'offset references cannot be authored')
        ca = net_pwd.createNode('cache',
                                None if neutral else safe_name + '_instcache')
        ca.setInput(0, inst)
        _set_parm(ca, 'behavior', 'all')
        # sample_f is deliberately LEFT ALONE: it defaults to `@fstart/@fend/@finc`,
        # the scene playback range, which is exactly what must be covered — the
        # cache freezes whatever passes through it outside its sampled frames, and
        # the chain's wind wrangle animates the instance orientations when enabled.
        # Pinning it to the CLIP range killed the wind dead in a scene whose range
        # differed (measured: orientations frozen at every frame). The asset's own
        # animation is unaffected either way; it resolves through its reference arc.

        rt = net_pwd.createNode('retimeinstances',
                                None if neutral else safe_name + '_retime')
        rt.setInput(0, ca)
        # `[*]` (every instance), though the H22 docs say a bare instancer path
        # means the same thing. It does in a simple hand-built stage, but in THIS
        # chain a bare path reproducibly matched nothing — silently, no error, no
        # retime. The discriminator is unexplained; `[*]` works in every case
        # tested, so it is what we author.
        _set_parm(rt, 'instances', '{}[*]'.format(_instancer_prim_path(inst)))
        _set_parm(rt, 'sourcemode', 0)      # Internal SOP
        _set_parm(rt, 'retimemethod', 0)    # Frame Offset and Time Scale
        _set_parm(rt, 'matchbyid', 1)

        mod = rt.node('sopnet/modify')
        bw = mod.createNode('attribwrangle', 'attribwrangle_offset_variants')
        bw.parm('class').set(2)  # point
        bw.setInput(0, mod.indirectInputs()[0])
        bw.parm('snippet').set(
            _merged_bucket_vex(spans) if spans else _OFFSET_BUCKET_VEX)
        _add_offset_bucket_wrangle_parms(bw, spans=spans,
                                       scatter_wrangle=scatter_wrangle)
        output = mod.node('from_lops')
        output.setInput(0, bw)
        input_position = mod.indirectInputs()[0].position()
        # Measured from the approved Modify Point Instances layout.
        bw.setPosition(input_position + hou.Vector2(-0.003, -1.1065))
        output.setPosition(input_position + hou.Vector2(0, -2.2471))
        return rt

    def _load_model_lop(self, entry: AssetEntry, net_pwd, renderer_name: str,
                         use_absolute: bool, force_material: bool = False,
                         compose_only: bool = False):
        """Import a geo asset into a Solaris/LOPs stage.

        Native USD → ``reference``/``sublayer``.  All other geo formats
        use the Component Builder pipeline (``componentgeometry`` →
        [``componentmaterial``] → ``componentoutput``).

        ``_usd_import_mode`` controls caching: ``bake`` writes a sidecar
        .usd (reused on later drops), ``sopcreate``/``auto`` builds the
        chain live without saving to disk.  MaterialX materials are
        embedded via ``componentmaterial`` when PBR textures are found.

        ``compose_only`` stops after the compose and returns the context
        dict :meth:`_finish_lop_instances` needs — the merged-crowd loader
        composes several members before deciding between ONE shared
        instance chain and per-entry chains.
        """
        from . import usd_baker
        material_type = _entry_build_params(entry).get('material_type', self._material_type)

        native_scatter = self._scatter_instances_requested(entry)

        src_abs   = entry.metadata.get('file', '')
        if not src_abs:
            return
        safe_name = _safe_node_name(entry.name)
        ext       = os.path.splitext(src_abs)[1].lower()
        is_usd    = ext in ('.usd', '.usda', '.usdc', '.usdz')
        if is_vdb(src_abs):
            self._load_volume_lop(entry, net_pwd, safe_name, src_abs, renderer_name, use_absolute)
            return
        if not is_usd:
            self._note(f"{entry.name}: non-USD asset rejected in LOPs ({ext})")
            return
        renderer_name = self._lop_material_renderer(renderer_name)

        lods = entry.metadata.get('lods', [])
        # The High/source mesh (HIGH_LOD sentinel) joins a bake only when
        # deliberately picked — never as an extra variant in the all-LODs bake.
        _sel_pre = entry.metadata.get('selected_lod')
        HIGH_LOD = 99
        lods = [d for d in lods if d.get('lod', 0) != HIGH_LOD or d.get('lod') == _sel_pre]
        lods_abs = lods  # keep absolute paths for cache_path_for
        if lods and not use_absolute:
            def _rel_lod(d):
                nd = dict(d, fbx=self._relativize(d['fbx'], allow_spaces=True))
                if nd.get('normal'):
                    nd['normal'] = self._relativize(nd['normal'],
                                                    allow_spaces=True)
                return nd
            lods = [_rel_lod(d) for d in lods if 'fbx' in d]

        # When a specific LOD is selected, reduce to that single entry so the
        # cache path encodes the LOD number and a LOD change triggers a fresh
        # bake (mirrors how plants handle selected_lod via cache_path_for_vars).
        selected_lod = entry.metadata.get('selected_lod')
        if selected_lod is not None and len(lods_abs) > 1:
            _abs_map = {d['lod']: d for d in lods_abs if 'lod' in d}
            if selected_lod in _abs_map:
                _chosen = _abs_map[selected_lod]
                src_abs  = _chosen.get('fbx', src_abs)
                lods_abs = [_chosen]
                _rel_map = {d['lod']: d for d in lods if 'lod' in d}
                lods = [_rel_map[selected_lod]] if selected_lod in _rel_map else [_chosen]

        # --- Resolve PBR textures for componentmaterial ---
        mat_specs = None
        library = entry.library
        multi_mat_sets = mat_channel_sets(entry)
        if library is not None:
            tex = texture_channels(library.get_asset_files(entry))
            if not tex and not multi_mat_sets and not os.path.splitext(
                    entry.metadata.get('file', ''))[1].lower().startswith('.usd'):
                # every Solaris mode passes here; native USD carries its own materials
                self._note('{}: no texture set found — geometry only'.format(entry.name))
            _rel = ((lambda v: v) if use_absolute
                    else (lambda v: self._relativize(v, allow_spaces=True)))
            if multi_mat_sets:
                mat_specs = self._mat_slot_specs(entry, renderer_name, _rel)
            elif tex:
                spec = {'name': safe_name, 'textures': {k: _rel(v) for k, v in tex.items()}}
                if self._should_thin_wall(entry, tex):
                    spec['thin_walled'] = True
                mat_specs = [spec]

        # --- Resolve per-format import settings (shared with SOP chain) ---
        rigged = _is_rigged_fbx_entry(entry, ext)
        ext_key = ('fbx_rigged' if rigged
                   else geo_ext_split(src_abs)[1].lstrip('.'))
        _gltf_lod = (entry.metadata.get('selected_lod')
                     if ext_key in ('gltf', 'glb') else None)
        defaults = _DEFAULT_IMPORT_SETTINGS.get(
            ext_key, _DEFAULT_IMPORT_SETTINGS['fbx'])
        if entry.metadata.get('_reader') == _CARGO_BRIDGE_READER:
            defaults = dict(defaults, scale=1.0)
        user_settings = self._import_settings.get(ext_key, {})
        from .libraries.obj_mtl import gltf_slot_attrib
        lop_settings = {
            'scale':        user_settings.get('scale',
                                              defaults['scale']),
            'attribdelete': user_settings.get('attribdelete',
                                              defaults['attribdelete']),
            'matchsize':    user_settings.get('matchsize',
                                              defaults['matchsize']),
            'material_slots': bool(gltf_slot_attrib(entry.metadata)),
        }

        # Per-asset override from preview panel, falls back to global pref.
        # Modes:
        #   'auto'              respect self._usd_import_mode (bake/sopcreate)
        #   'cached'            reference existing sidecar USD
        #   'component_builder' build live chain, NEVER save; scaffold empty
        #                       matlib+componentmaterial if no textures
        #   'rebuild_usd'       build live chain, ALWAYS save (ignore global)
        #   'sopcreate'         lightweight sopcreate LOP
        lop_mode = entry.metadata.get('lop_import_mode', 'auto')
        # Rigged now respects the normal mode (build_skel_component bakes UsdSkel); the old blanket sopcreate force predated it.

        use_sopcreate = (lop_mode == 'sopcreate'
                         or (lop_mode == 'auto'
                             and self._usd_import_mode == 'sopcreate'))
        force_save    = lop_mode == 'rebuild_usd'          # always save
        suppress_save = (lop_mode == 'component_builder'
                         or (lop_mode == 'auto'
                             and self._usd_import_mode == 'component_builder'))
        if native_scatter and use_sopcreate and not rigged:
            use_sopcreate = False
            suppress_save = True
        # An animated $F sequence used to force SOP Create here, on the grounds that a
        # component prototype "would freeze on the current frame". That is true of a
        # LIVE componentgeometry (one cook authors one frame) but NOT of a disk bake,
        # which is file-backed with every frame — and only the baked/referenced route
        # can carry the loop clip and the per-instance retime. So the import mode is
        # left to decide, exactly like a static asset.
        use_cache = (lop_mode == 'cached'
                     or (lop_mode == 'auto' and self._prefer_cached_usd
                         and not use_sopcreate and not suppress_save))
        scaffold_empty_mat = (not mat_specs and (suppress_save or force_material))

        native_pieces = []
        native_variants = []
        # A rigged FBX's bonedeform chain never splits by piece, so it has no
        # per-piece variant set to explode — scatter it as one prototype.
        if native_scatter and ext == '.fbx' and not rigged:
            pieces = usd_baker.detect_piece_names(src_abs)
            nested = any('/' in str(piece) for piece in pieces)
            if (not nested and self._decide_scatter_pieces(entry.name, pieces)
                    and not scaffold_empty_mat):
                native_pieces = pieces
                native_variants = usd_baker.piece_variant_labels(pieces)

        # Resolved cache root — either `$HIP` (pref on) or the asset's
        # own folder. Passed into every cache_path_for* call below so
        # we look up / write to the same place consistently.
        asset_cache_root = self._cache_root(os.path.dirname(src_abs))

        final_node = None
        geo_sc = None
        net_before = set(net_pwd.children())
        # the composed .usd, absolute — read back for the loop clip and the
        # per-instance retime, both of which need the asset's own frame range
        anim_cache = None
        pack_file = ''
        stale_builder_cache = ''
        incompatible_cache = False
        reuse_requested = lop_mode == 'cached'
        rebake_requested = False
        if is_usd:
            anim_cache = src_abs
            final_node = self._make_usd_compose(
                net_pwd, safe_name,
                src_abs if use_absolute else self._relativize(src_abs, allow_spaces=True),
                loop_abs=src_abs if entry.metadata.get('loop') else None)
        elif use_sopcreate:
            resolved = src_abs if use_absolute else self._relativize(src_abs, allow_spaces=True)
            sc = usd_baker.build_sopcreate(
                resolved,
                stage_node=net_pwd,
                import_settings=lop_settings,
                safe_name=safe_name,
                selected_lod=_gltf_lod,
                rigged=rigged,
                frame_range=_effective_bake_frame_range(entry, src_abs),
                loop=bool(entry.metadata.get('loop')),
            )
            geo_sc = sc
            final_node = self._create_lop_material_chain(
                entry, net_pwd, sc, renderer_name, use_absolute,
                dedicated_matlib=True,
                import_scale=lop_settings['scale'],
                force_material=force_material)
        elif use_cache:
            # Pick the FIRST candidate root with a cache file (preferred
            # wins). If only the alternate has a cache, prompt the user
            # once per session: use it, re-bake to preferred, or cancel.
            cached = ''
            came_from_alt = False
            for i, _root in enumerate(
                    self._candidate_cache_roots(os.path.dirname(src_abs))):
                cand = (usd_baker.find_lods_cache(lods_abs, cache_root=_root,
                                                  renderer=renderer_name,
                                                  renderer_suffix=self._usd_renderer_suffix)
                        if len(lods) > 1
                        else usd_baker.find_model_cache(src_abs, cache_root=_root,
                                                        renderer=renderer_name,
                                                        selected_lod=_gltf_lod,
                                                        renderer_suffix=self._usd_renderer_suffix))
                if cand:
                    cached = cand
                    came_from_alt = (i > 0)
                    break
            if cached and came_from_alt:
                choice = self._resolve_alt_cache_choice(cached)
                if choice == 'cancel':
                    return
                if choice == 'rebake':
                    rebake_requested = True
                    cached = ''  # fall through to the re-bake path
            incompatible_cache = bool(cached) and not usd_baker.is_current_material_builder(cached, renderer_name, material_type)
            if incompatible_cache and not reuse_requested and usd_baker.can_write_output(cached, asset_cache_root):
                stale_builder_cache = cached
            fresh = False
            if cached:
                if entry.metadata.get('is_sequence'):
                    fresh = usd_baker.is_fresh_seq(
                        entry.metadata.get('members'),
                        entry.metadata.get('frame_range'), cached)
                elif len(lods) > 1:
                    fresh = usd_baker.is_fresh_lods(lods_abs, cached)
                elif rigged:
                    fresh = usd_baker.is_fresh_skel(src_abs, cached)
                else:
                    lone_abc_fr = _effective_bake_frame_range(entry, src_abs)
                    fresh = (usd_baker.is_fresh_abc_anim(src_abs, lone_abc_fr, cached)
                             if lone_abc_fr else usd_baker.is_fresh(src_abs, cached))
            if fresh and native_variants:
                from . import usd_catalog
                cached_variants = usd_catalog.geo_prototype_variants(cached)
                fresh = set(native_variants).issubset(cached_variants)
            if fresh:
                fresh = usd_baker.is_current_material_builder(cached, renderer_name, material_type)
            if fresh:
                from .libraries import obj_mtl
                fresh = obj_mtl.cache_fresh(entry, cached)
            # Explicit "Use Cached USD" references whatever cache exists (skip the freshness gate that would re-bake); Auto keeps it.
            if fresh or (reuse_requested and cached):
                compose_path = (cached if use_absolute
                                else self._relativize(cached, allow_spaces=True))
                anim_cache = cached
                pack_file = compose_path
                final_node = self._make_usd_compose(
                    net_pwd, safe_name, compose_path,
                    loop_abs=cached if entry.metadata.get('loop') else None)

        if final_node is None and not is_usd:
            if lop_mode == 'cached' and not cached and not rebake_requested:
                # Use Cached USD with no cache on disk: never bake — just report.
                self._note('{}: no cached USD to reference yet — bake it first '
                           '(Auto or Bake USD)'.format(entry.name))
                return
            if force_save or rebake_requested or (incompatible_cache and not reuse_requested):
                save = True
            elif suppress_save:
                save = False
            else:
                save = False
                if self._usd_import_mode == 'bake' or (
                        self._usd_import_mode == 'auto'
                        and usd_baker.can_write_cache(
                            src_abs, cache_root=asset_cache_root)):
                    save = True

            resolved = src_abs if use_absolute else self._relativize(src_abs, allow_spaces=True)
            # cache_path_for needs an absolute path for disk I/O;
            # the $VAR-relative path is only for the file SOP.
            if stale_builder_cache:
                out_path = stale_builder_cache
            elif len(lods) > 1:
                out_path = usd_baker.cache_path_for_lods(
                    lods_abs, cache_root=asset_cache_root, renderer=renderer_name,
                    renderer_suffix=self._usd_renderer_suffix)
            else:
                out_path = usd_baker.cache_path_for(
                    src_abs, cache_root=asset_cache_root, renderer=renderer_name,
                    selected_lod=_gltf_lod, renderer_suffix=self._usd_renderer_suffix)
            if incompatible_cache and not force_save and not reuse_requested:
                save = usd_baker.can_write_output(out_path, asset_cache_root)
            if mat_specs:
                _bldr = self._get_builder(renderer_name)
                if _bldr is not None:
                    _bp = _entry_build_params(entry)
                    _bp.setdefault('bump_mode', self._bump_mode)
                    _bp.setdefault('material_type', self._material_type)
                    _bp.setdefault('uv_mode', entry.metadata.get(
                        'uv_mode', self._uv_mode))
                    for _sp in mat_specs:
                        _sp['builder'] = _bldr
                        _sp.setdefault('params', _bp)

            # Detected here, not beside the scatter test: a fresh cache
            # short-circuits before this point, so a hit never pays the
            # geometry load. Runs whether or not instances were asked for —
            # this bake and the gallery's share one cache file, so they must
            # agree on which graph wrote it.
            native_pack = []
            if ext == '.fbx' and not rigged and not native_pieces:
                _names = usd_baker.detect_piece_names(src_abs)
                if usd_baker.is_asset_pack(_names):
                    native_pack = _names

            with _usd_bake_progress(entry) if save else contextlib.nullcontext():
                if rigged:
                    # One builder for both: save=True bakes (Auto/Bake USD); save=False lays the same graph down live ("USD Skel") to tweak before baking.
                    cached_path, final_node = usd_baker.build_skel_component(
                        resolved,
                        stage_node=net_pwd,
                        materials=mat_specs,
                        save_to_disk=save,
                        output_path=out_path,
                        import_settings=lop_settings,
                        proxy_reduce_pct=self._proxy_reduce_pct,
                        loop=bool(entry.metadata.get('loop')),
                        renderer=renderer_name,
                    )
                elif native_pack:
                    cached_path, final_node = usd_baker.build_assembly_pack(
                        resolved,
                        native_pack,
                        stage_node=net_pwd,
                        materials=mat_specs,
                        save_to_disk=save,
                        output_path=out_path,
                        import_settings=lop_settings,
                        asset_name=entry.name,
                        proxy_reduce_pct=self._proxy_reduce_pct,
                        renderer=renderer_name,
                    )
                elif native_pieces:
                    cached_path, final_node = usd_baker.build_component_with_pieces(
                        resolved,
                        native_pieces,
                        stage_node=net_pwd,
                        proxy_reduce_pct=self._proxy_reduce_pct,
                        materials=mat_specs,
                        save_to_disk=save,
                        output_path=out_path,
                        import_settings=lop_settings,
                        asset_name=entry.name,
                        renderer=renderer_name,
                    )
                elif len(lods) > 1:
                    cached_path, final_node = usd_baker.build_component_with_lods(
                        lods,
                        stage_node=net_pwd,
                        proxy_reduce_pct=self._proxy_reduce_pct,
                        materials=mat_specs,
                        save_to_disk=save,
                        output_path=out_path,
                        import_settings=lop_settings,
                        renderer=renderer_name,
                    )
                else:
                    cached_path, final_node = usd_baker.build_component(
                        resolved,
                        stage_node=net_pwd,
                        proxy_reduce_pct=self._proxy_reduce_pct,
                        materials=mat_specs,
                        save_to_disk=save,
                        output_path=out_path,
                        import_settings=lop_settings,
                        scaffold_empty_material=scaffold_empty_mat,
                        selected_lod=_gltf_lod,
                        frame_range=_effective_bake_frame_range(entry, src_abs),
                        loop=bool(entry.metadata.get('loop')),
                        renderer=renderer_name,
                    )
            if cached_path:
                builder_nodes = set(net_pwd.children()) - net_before
                compose_path = (cached_path if use_absolute
                                else self._relativize(cached_path, allow_spaces=True))
                anim_cache = cached_path
                pack_file = compose_path
                final_node = self._make_usd_compose(
                    net_pwd, safe_name, compose_path,
                    loop_abs=cached_path if entry.metadata.get('loop') else None)
                if self._cleanup_after_bake:
                    for n in builder_nodes:
                        n.destroy()

        if anim_cache and ext == '.fbx' and not rigged:
            from . import usd_catalog
            pack_paths = usd_catalog.pack_component_paths(anim_cache)
            if pack_paths:
                usd_catalog.queue_pack_thumbnails_for_usd(anim_cache, pack_paths)

        if final_node is None:
            return

        ctx = {'entry': entry, 'final_node': final_node, 'anim_cache': anim_cache,
               'safe_name': safe_name, 'geo_sc': geo_sc, 'pack_file': pack_file,
               'native_variants': native_variants, 'net_before': net_before}
        if compose_only:
            return ctx
        return self._finish_lop_instances(net_pwd, ctx)

    def _finish_lop_instances(self, net_pwd, ctx):
        """Post-compose half of :meth:`_load_model_lop`: the per-copy timing
        note, the Create Instances chain, the drop xform, flags and placement.
        Split so :meth:`load_merged_crowd` can compose several members first and
        hand each one back here when the merged crowd peels to per-entry
        chains. ``ctx['native_variants']`` is authoritative — recomputing it
        would re-run ``detect_piece_names``, a geometry load."""
        from . import usd_baker

        entry = ctx['entry']
        final_node = ctx['final_node']
        anim_cache = ctx['anim_cache']
        safe_name = ctx['safe_name']
        geo_sc = ctx['geo_sc']
        pack_file = ctx['pack_file']
        native_variants = ctx['native_variants']
        native_scatter = self._scatter_instances_requested(entry)

        # per-copy timing still needs a referenced cache; Loop no longer does
        if anim_cache is None and entry.metadata.get('create_instances')                 and is_animated_model_entry(entry):
            self._note('{}: per-copy timing needs a baked USD — this import mode '
                       'builds a live chain, so every copy plays in step. Set USD '
                       'Import to Auto or Bake.'.format(entry.name))

        if entry.metadata.get('create_instances', False):
            # only a referenced cache can be retimed: the prototype has to keep a
            # reference arc to a file holding all its time samples
            _spec = usd_baker.clip_loop_spec(anim_cache) if anim_cache else None
            _retime = _spec[2:] if _spec else None
            if native_scatter:
                prototypes, proto_pattern = self._explode_lop_geo_variants(
                    net_pwd, final_node, safe_name, native_variants)
                final_node = self._build_lop_scatter_instances_chain(
                    net_pwd, prototypes, safe_name, proto_pattern,
                    retime_range=_retime,
                    pack_models=entry.metadata.get('pack_models'),
                    pack_file=pack_file)
                if _retime:
                    final_node = self._add_instance_retime(
                        net_pwd, final_node, safe_name, _retime)
            else:
                point_inst = self._point_instancer_requested(entry)
                builder = (self._build_lop_point_instancer_chain if point_inst
                           else self._build_lop_instance_chain)
                # a Point Instancer re-roots a nested prototype into reference
                # entries of its own, so it needs the PORTABLE compose path. The
                # fallback, `spec.layer.identifier`, is an expanded local path —
                # written into the scene, it breaks the prototypes on another
                # machine while the compose node it came from stays portable.
                extra = {'pack_file': pack_file} if point_inst else {}
                pack_scope = self._pack_prototypes_scope(
                    final_node,
                    self._lop_default_prim_path(final_node, safe_name))
                pieces = [] if pack_scope else self._sop_pieces(geo_sc)
                if pack_scope:
                    # a kit instances its MODELS, never the assembly; no piece
                    # prompt either — the card and the picker are the choice
                    chosen = self._pack_proto_paths(
                        final_node, pack_scope,
                        entry.metadata.get('pack_models'))
                    # a kit's models sit inside the compose's own reference arc, so
                    # the Point Instancer builder re-roots them through per-model
                    # file stand-ins itself (see _referenceable_prototypes)
                    final_node = builder(
                        net_pwd, final_node, safe_name,
                        proto_include_pattern=' '.join(chosen),
                        n_variants=len(chosen),
                        retime_range=_retime,
                        measure_prim_path=pack_scope,
                        **extra)
                elif (not any('/' in str(p) for p in pieces)
                        and self._decide_scatter_pieces(entry.name, pieces)):
                    final_node = builder(
                        net_pwd, final_node, safe_name,
                        geo_sopcreate=geo_sc,
                        proto_include_pattern='/{}/*'.format(safe_name),
                        n_variants=len(pieces),
                        retime_range=_retime,
                        **extra)
                else:
                    final_node = builder(
                        net_pwd, final_node, safe_name,
                        geo_sopcreate=geo_sc,
                        proto_include_pattern='/{}'.format(safe_name),
                        force_single_variant=len(pieces) > 1,
                        retime_range=_retime,
                        **extra)

        final_node = self._apply_drop_world_pos_lop(net_pwd, final_node)
        try:
            final_node.setDisplayFlag(True)
            final_node.setRenderFlag(True)
        except Exception:
            pass

        _place_new_nodes(net_pwd, ctx['net_before'], self._drop_pos_in_network(),
                         anchor=final_node, layout=True)

    def find_model_usd(self, entry: AssetEntry, renderer_name: str) -> str:
        return find_model_usd(entry, renderer_name, self._model_cache_roots(entry),
                              self._usd_renderer_suffix,
                              _entry_build_params(entry).get('material_type', self._material_type))

    def model_usd_path(self, entry: AssetEntry, renderer_name: str) -> str:
        return model_usd_path(entry, renderer_name, self._model_cache_roots(entry),
                              self._usd_renderer_suffix,
                              _entry_build_params(entry).get('material_type', self._material_type))

    def _model_cache_roots(self, entry: AssetEntry) -> list:
        # candidate_cache_roots, not _cache_root: the gallery calls this while listing, where the untitled-scene dialog must not pop
        src_dir = os.path.dirname(entry.metadata.get('file', '')) or entry.folder_path or ''
        return self._candidate_cache_roots(src_dir)

    def _mat_slot_specs(self, entry: AssetEntry, renderer_name: str, _rel):
        """One spec per texture set, tagged with the geometry SLOT it binds to.

        The Component Builder routes bind these per face (GeomSubsets); a plain
        multi-spec list would be read as material variants instead."""
        mat_sets = mat_channel_sets(entry)
        if not mat_sets:
            return None
        bldr = self._get_builder(renderer_name)
        bp = _entry_build_params(entry)
        bp.setdefault('bump_mode', self._bump_mode)
        bp.setdefault('material_type', self._material_type)
        bp.setdefault('uv_mode', entry.metadata.get('uv_mode', self._uv_mode))
        specs = []
        from .libraries import obj_mtl
        mtl_stamp = obj_mtl.material_stamp(entry)
        slot_attrib = _model_slot_attrib(entry) or self._material_assign_attr
        for mat, tex in sorted(mat_sets.items()):
            tex = {k: _rel(v) for k, v in tex.items()}
            spec = {'name': _usd_safe_name(mat), 'slot': mat, 'textures': tex,
                    'slot_attrib': slot_attrib}
            if self._should_thin_wall(entry, tex):
                spec['thin_walled'] = True
            if bldr is not None:
                spec['builder'] = bldr
                spec['shared_params'] = bp
                spec['params'] = obj_mtl.slot_params(entry, mat, bp)
            if mtl_stamp:
                spec['obj_mtl_stamp'] = mtl_stamp
            specs.append(spec)
        return specs

    def _gallery_mat_specs(self, entry: AssetEntry, renderer_name: str, _rel):
        if entry.library is None:
            return None
        slot_specs = self._mat_slot_specs(entry, renderer_name, _rel)
        if slot_specs:
            return slot_specs
        tex = {k: _rel(v) for k, v in texture_channels(entry.library.get_asset_files(entry)).items()}
        if not tex:
            self._note('{}: no texture set found — geometry only'.format(entry.name))
            return None
        spec = {'name': _safe_node_name(entry.name), 'textures': tex}
        if self._should_thin_wall(entry, tex):
            spec['thin_walled'] = True
        bldr = self._get_builder(renderer_name)
        if bldr is not None:
            bp = _entry_build_params(entry)
            bp.setdefault('bump_mode', self._bump_mode)
            bp.setdefault('material_type', self._material_type)
            bp.setdefault('uv_mode', entry.metadata.get('uv_mode', self._uv_mode))
            spec['builder'] = bldr
            spec['params'] = bp
        return [spec]

    def bake_model_usd(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False) -> str:
        """Bake a model entry to its USD cache (no reference node) and return the path.
        Builder nodes are created under /stage and removed afterwards."""
        with _usd_bake_progress(entry):
            return self._bake_model_usd(entry, renderer_name, use_absolute)

    def _bake_model_usd(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False) -> str:
        from . import usd_baker
        _rel = (lambda p: p) if use_absolute else (lambda p: self._relativize(p, allow_spaces=True))
        if plant_bake_plan(entry)[0]:
            return self._bake_plant_usd(entry, renderer_name, _rel)
        src_abs, lods, gltf_lod = model_bake_plan(entry)
        if not src_abs:
            return ''
        if _is_rigged_fbx_entry(entry, os.path.splitext(src_abs)[1]):
            return self._bake_rigged_usd(entry, src_abs, renderer_name, _rel)
        mat_specs = self._gallery_mat_specs(entry, renderer_name, _rel)
        ext_key = geo_ext_split(src_abs)[1].lstrip('.')
        defaults = _DEFAULT_IMPORT_SETTINGS.get(ext_key, _DEFAULT_IMPORT_SETTINGS['fbx'])
        if entry.metadata.get('_reader') == _CARGO_BRIDGE_READER:
            defaults = dict(defaults, scale=1.0)
        user_settings = self._import_settings.get(ext_key, {})
        lop_settings = {k: user_settings.get(k, defaults[k]) for k in ('scale', 'attribdelete', 'matchsize')}
        from .libraries.obj_mtl import gltf_slot_attrib
        lop_settings['material_slots'] = bool(gltf_slot_attrib(entry.metadata))
        cache_root = self._model_cache_roots(entry)[0]
        out_path = self.model_usd_path(entry, renderer_name)
        if not usd_baker.can_write_output(out_path, cache_root):
            raise RuntimeError('USD cache location is not writable: {}'.format(out_path))
        stage = hou.node('/stage')
        before = set(stage.children())
        displayed = next((n for n in before if getattr(n, 'isDisplayFlagSet', lambda: False)()), None)
        pieces = []
        pack = []
        if os.path.splitext(src_abs)[1].lower() == '.fbx':
            pieces = usd_baker.detect_piece_names(src_abs)
            if usd_baker.is_asset_pack(pieces):
                pack, pieces = pieces, []
            elif not self._pieces_look_like_variants(pieces):
                pieces = []   # an assembly (wall/roof/door) bakes whole
        try:
            if pack:
                # a kit of many models: an assembly of per-model components,
                # one gallery card each (usd_catalog.pack_card_paths)
                cached_path, _ = usd_baker.build_assembly_pack(
                    _rel(src_abs), pack, stage_node=stage,
                    materials=mat_specs, save_to_disk=True, output_path=out_path,
                    import_settings=lop_settings, asset_name=entry.name,
                    proxy_reduce_pct=self._proxy_reduce_pct, renderer=renderer_name)
            elif pieces:
                # pieces beat LODs, the plants precedent: one source LOD, a
                # 'geo' variant per piece + merged 'All' default
                cached_path, _ = usd_baker.build_component_with_pieces(
                    _rel(src_abs), pieces, stage_node=stage,
                    proxy_reduce_pct=self._proxy_reduce_pct,
                    materials=mat_specs, save_to_disk=True, output_path=out_path,
                    import_settings=lop_settings, asset_name=entry.name, renderer=renderer_name)
            elif len(lods) > 1:
                rel_lods = [dict(d, fbx=_rel(d['fbx']), **({'normal': _rel(d['normal'])} if d.get('normal') else {}))
                            for d in lods]
                cached_path, _ = usd_baker.build_component_with_lods(
                    rel_lods, stage_node=stage, proxy_reduce_pct=self._proxy_reduce_pct,
                    materials=mat_specs, save_to_disk=True, output_path=out_path,
                    import_settings=lop_settings, renderer=renderer_name)
            else:
                cached_path, _ = usd_baker.build_component(
                    _rel(src_abs), stage_node=stage, proxy_reduce_pct=self._proxy_reduce_pct,
                    materials=mat_specs, save_to_disk=True, output_path=out_path,
                    import_settings=lop_settings, selected_lod=gltf_lod,
                    frame_range=_effective_bake_frame_range(entry, src_abs), renderer=renderer_name)
        finally:
            for n in set(stage.children()) - before:
                n.destroy()
            if displayed is not None:
                try:
                    displayed.setDisplayFlag(True)
                except hou.ObjectWasDeleted:
                    pass
        return cached_path or ''

    def _bake_rigged_usd(self, entry: AssetEntry, src_abs: str,
                         renderer_name: str, _rel) -> str:
        """Bake a rigged FBX to a self-contained UsdSkel component cache, binding
        the scanned material like other gallery bakes. The FBX is consumed at bake
        time (absolute *src_abs*); only the material's textures stay external, so
        the specs honor the library's relative-path preference via *_rel*."""
        from . import usd_baker
        mat_specs = self._gallery_mat_specs(entry, renderer_name, _rel)
        cache_root = self._model_cache_roots(entry)[0]
        out_path = self.model_usd_path(entry, renderer_name)
        if not usd_baker.can_write_output(out_path, cache_root):
            raise RuntimeError(
                'USD cache location is not writable: {}'.format(out_path))
        stage = hou.node('/stage')
        before = set(stage.children())
        displayed = next((n for n in before
                          if getattr(n, 'isDisplayFlagSet', lambda: False)()), None)
        try:
            cached_path, _ = usd_baker.build_skel_component(
                src_abs, stage_node=stage, materials=mat_specs,
                save_to_disk=True, output_path=out_path,
                proxy_reduce_pct=self._proxy_reduce_pct, renderer=renderer_name)
        finally:
            for n in set(stage.children()) - before:
                n.destroy()
            if displayed is not None:
                try:
                    displayed.setDisplayFlag(True)
                except hou.ObjectWasDeleted:
                    pass
        return cached_path or ''

    def _bake_plant_usd(self, entry: AssetEntry, renderer_name: str, _rel) -> str:
        """Bake a multi-variant plant to its vars cache (``geo`` variant set,
        one variant per Var) — the headless mirror of _load_plant_lop's builder
        branch, minus the scene wiring."""
        from . import usd_baker
        vars_data, selected_lod = plant_bake_plan(entry)
        mat_specs = self._gallery_mat_specs(entry, renderer_name, _rel)
        defaults = _DEFAULT_IMPORT_SETTINGS['fbx']
        user_settings = self._import_settings.get('fbx', {})
        lop_settings = {k: user_settings.get(k, defaults[k]) for k in ('scale', 'attribdelete', 'matchsize')}
        cache_root = self._model_cache_roots(entry)[0]
        out_path = self.model_usd_path(entry, renderer_name)
        if not usd_baker.can_write_output(out_path, cache_root):
            raise RuntimeError('USD cache location is not writable: {}'.format(out_path))
        rel_vars = [dict(var, lods=[dict(l, fbx=_rel(l['fbx']))
                                    for l in var.get('lods', []) if 'fbx' in l])
                    for var in vars_data]
        stage = hou.node('/stage')
        before = set(stage.children())
        displayed = next((n for n in before if getattr(n, 'isDisplayFlagSet', lambda: False)()), None)
        try:
            cached_path, _ = usd_baker.build_component_with_vars(
                rel_vars, selected_lod=selected_lod, asset_name=entry.name,
                stage_node=stage, proxy_reduce_pct=self._proxy_reduce_pct,
                materials=mat_specs, save_to_disk=True, output_path=out_path,
                import_settings=lop_settings, renderer=renderer_name)
        finally:
            for n in set(stage.children()) - before:
                n.destroy()
            if displayed is not None:
                try:
                    displayed.setDisplayFlag(True)
                except hou.ObjectWasDeleted:
                    pass
        return cached_path or ''

    def _material_bake_stamp(self, entry: AssetEntry, renderer_name: str,
                             textures: dict = None) -> str:
        from . import usd_baker
        tex = material_textures(entry) if textures is None else textures
        settings = {
            'builder':       renderer_name,
            'material_type': self._material_type,
            'bump_mode':     self._bump_mode,
            'uv_mode':       entry.metadata.get('uv_mode', self._uv_mode),
            'absolute':      bool(self._use_absolute_paths),
            'thin_walled':   bool(self._should_thin_wall(entry, tex)),
            'params':        _entry_build_params(entry),
            'textures':      sorted(tex.items()),
        }
        if renderer_name == 'Karma':
            settings['builder_version'] = 'kma2'
            if (self._material_type == 'openpbr'
                    and (settings['params'].get('standard_surface') or {}).get('opacity') is not None):
                settings['preview_opacity_version'] = 1
        elif renderer_name == 'MaterialX':
            settings['builder_version'] = 'mtlx1'
            settings['shader_available'] = self._material_type != 'openpbr' or hou.nodeType(
                hou.vopNodeTypeCategory(), 'mtlxopen_pbr_surface') is not None
        return usd_baker.material_stamp(settings)

    def _material_build_params(self, entry: AssetEntry) -> dict:
        """Build params for a gallery material — one source for the bake and its stamp."""
        params = _entry_build_params(entry)
        params.setdefault('bump_mode', self._bump_mode)
        params['material_type'] = self._material_type
        params.setdefault('uv_mode', entry.metadata.get('uv_mode', self._uv_mode))
        return params

    def _material_cache_roots(self, entry: AssetEntry, textures=None) -> list:
        return self._candidate_cache_roots(material_source_dir(entry, textures))

    def find_material_usd(self, entry: AssetEntry, renderer_name: str) -> str:
        tex = material_textures(entry)
        return find_material_usd(entry, self._material_cache_roots(entry, tex), tex,
                                 self._material_bake_stamp(entry, renderer_name, tex), renderer_name)

    def material_usd_path(self, entry: AssetEntry, renderer_name: str) -> str:
        tex = material_textures(entry)
        return material_usd_path(entry, self._material_cache_roots(entry, tex), tex,
                                 self._material_bake_stamp(entry, renderer_name, tex), renderer_name)

    def bake_material_usd(self, entry: AssetEntry, renderer_name: str) -> str:
        """Bake a material entry to a standalone USD cache and return the path.
        Builder nodes are created under /stage and removed afterwards.

        Path mode comes from ``_use_absolute_paths`` rather than an argument, so
        what gets authored can never disagree with what the stamp recorded."""
        from . import usd_baker
        use_absolute = self._use_absolute_paths
        textures = material_textures(entry)
        if not textures:
            self._note('{}: no texture set found — material not baked'.format(entry.name))
            return ''
        roots = self._material_cache_roots(entry, textures)
        if not roots:
            return ''
        if not usd_baker.can_write_cache('', cache_root=roots[0]):
            raise RuntimeError('USD cache location is not writable: {}'.format(roots[0]))
        out_path = self.material_usd_path(entry, renderer_name)
        if not out_path:
            return ''
        mat_name = _usd_safe_name(entry.name)
        _rel = (lambda p: p) if use_absolute else (lambda p: self._relativize(p, allow_spaces=True))
        spec = {'name': mat_name, 'textures': {k: _rel(v) for k, v in textures.items()}}
        if self._should_thin_wall(entry, textures):
            spec['thin_walled'] = True
        builder = self._get_builder(renderer_name)
        if builder is not None:
            spec['builder'] = builder
            spec['params'] = self._material_build_params(entry)
        stage = hou.node('/stage')
        before = set(stage.children())
        displayed = next((n for n in before if getattr(n, 'isDisplayFlagSet', lambda: False)()), None)
        try:
            path = usd_baker.bake_material(
                stage, spec, mat_name, out_path,
                stamp=self._material_bake_stamp(entry, renderer_name, textures))
        finally:
            for n in set(stage.children()) - before:
                n.destroy()
            if displayed is not None:
                try:
                    displayed.setDisplayFlag(True)
                except hou.ObjectWasDeleted:
                    pass
        return path or ''

    def _build_piece_branches(self, parent, source, reserved):
        """Tapped off the merged stream so pieces keep xform/material; *reserved*
        is the merged OUT's name. ponytail: N blasts each cook the full stream
        (48 pieces / 4M prims ≈ 4 s) — one split SOP if a kit outgrows that."""
        try:
            pieces = _geo_pieces(source.geometry())
        except Exception:
            pieces = []
        nodes = []
        taken = {reserved}
        for label, pattern in pieces:
            base = safe = _safe_node_name(label)
            n = 1
            while safe in taken:
                n += 1
                safe = '{}_{}'.format(base, n)
            taken.add(safe)
            blast = parent.createNode('blast', 'isolate_{}'.format(safe))
            blast.setInput(0, source)
            blast.parm('group').set(pattern)
            blast.parm('negate').set(1)
            out = parent.createNode('null', 'OUT_{}'.format(safe))
            out.setInput(0, blast)
            nodes += [blast, out]
        if nodes:
            switch = parent.createNode('switch', 'switch_pieces')
            for i, out in enumerate(nodes[1::2]):
                switch.setInput(i, out)
            nodes.append(switch)
        return nodes

    def _build_piece_objects(self, parent, new_nodes, safe_name, renderer_name,
                             hide_source, net=None):
        """One geo (object_merge -> OUT_<piece>) per piece beside the container —
        in *net*, the subnet `_load_model` made for it, else a fresh `<asset>_pieces`
        subnet at /obj when the import landed in a user's own network (never the
        user's parent, whatever it is). The container is hidden when SoulAssetLib created
        it, or every piece would draw twice."""
        main_out = new_nodes[-1]
        outs = [n for n in new_nodes if n.type().name() == 'null'
                and n.name().startswith('OUT_') and n != main_out]
        if not outs:
            return None
        if net is None:
            obj = hou.node('/obj')
            net = obj.createNode('subnet', '{}_pieces'.format(safe_name))
            _place_new_obj_node(obj, net)
        for out in outs:
            piece = out.name()[len('OUT_'):]
            geo = net.createNode('geo', piece, run_init_scripts=True)
            self._apply_renderer_obj_properties(geo, renderer_name)
            merge = geo.createNode('object_merge', 'import_{}'.format(piece))
            merge.parm('objpath1').set(merge.relativePathTo(out))
            # 'Into This Object' would cancel the piece's own transform; take the
            # source's world transform once instead so the piece stays movable.
            merge.parm('xformtype').set('none')
            geo.setWorldTransform(parent.worldTransform())
            merge.setDisplayFlag(True)
            merge.setRenderFlag(True)
        net.layoutChildren()
        if hide_source:
            parent.setDisplayFlag(False)
        return net

    def _build_model_sop_chain(self, entry: AssetEntry, parent, file_node,
                               renderer_name: str, use_absolute: bool):
        """Append xform → [attribdelete] → [material] → [matchsize] → OUT null.

        Returns (mat_parent, new_nodes) where new_nodes is the list of all newly
        created SOP nodes (excluding mat_parent, which is positioned separately).
        """
        if self._entry_is_atlas(entry):
            # Atlases use a generated grid, not a file on disk — pull
            # defaults from the dedicated 'atlas' entry (scale=1.0).
            ext = 'atlas'
        else:
            ext = geo_ext_split(entry.metadata.get('file', ''))[1].lstrip('.')
        # 'ext' itself must stay 'fbx' for the checks further down.
        rigged = _is_rigged_fbx_entry(entry, ext)
        settings_key = 'fbx_rigged' if rigged else ext
        defaults = _DEFAULT_IMPORT_SETTINGS.get(settings_key, _DEFAULT_IMPORT_SETTINGS['fbx'])
        if entry.metadata.get('_reader') == _CARGO_BRIDGE_READER:
            defaults = dict(defaults, scale=1.0)
        user     = self._import_settings.get(settings_key, {})

        scale          = user.get('scale',        defaults['scale'])
        do_attribdel   = user.get('attribdelete', defaults['attribdelete'])
        do_material    = user.get('material_sop', defaults['material_sop'])
        force_material = entry.metadata.pop('_force_material', False)
        do_material    = do_material or force_material
        matchsize_mode = user.get('matchsize',    defaults['matchsize'])

        current   = file_node
        new_nodes = []  # tracks every new SOP node for scoped layoutChildren

        if self._simple_import:
            safe_name = _safe_node_name(entry.name)
            out_null = parent.createNode('null', 'OUT_{}'.format(safe_name))
            out_null.setInput(0, current)
            out_null.setDisplayFlag(True)
            out_null.setRenderFlag(True)
            new_nodes.append(out_null)
            return None, new_nodes

        # xform — default 0.01 (cm → m); user-configurable per format.
        # Skipped for atlas: the 1m grid carrier already emits geometry at metres,
        # so the xform would be a no-op.
        if entry.asset_type != 'atlas':
            xform = parent.createNode('xform', 'xform')
            xform.setInput(0, current)
            xform.parm('scale').set(scale)
            current = xform
            new_nodes.append(xform)

        # Plants: blast per unique name variant so each variant is a separate branch.
        # Runs before attribdelete so FBX prim attributes (fbx_node_name) are still
        # present — attribdelete would strip them before we could read them.
        variant_split = False
        if entry.asset_type == 'plant':
            split_attr = None
            variants   = []
            try:
                geo = current.geometry()
                if geo:
                    for attr in ('name', 'fbx_node_name'):
                        if geo.findPrimAttrib(attr):
                            all_vals = sorted(set(
                                p.stringAttribValue(attr) for p in geo.prims()
                                if p.stringAttribValue(attr)
                            ))
                            if ext in ('gltf', 'glb') and all_vals:
                                sel = entry.metadata.get('selected_lod', 0)
                                def _lod_of(n, _re=_GLTF_LOD_RE):
                                    m = _re.search(n)
                                    return int(m.group(1)) if m else 0
                                vals = [v for v in all_vals if _lod_of(v) == sel]
                                if not vals:
                                    vals = [v for v in all_vals if _lod_of(v) == 0]
                            else:
                                vals = all_vals
                            if len(vals) > 1:
                                split_attr = attr
                                variants   = vals
                                break
            except Exception:
                pass
            if variants:
                variant_split = True
                blast_nodes = []
                for val in variants:
                    safe_val = re.sub(r'[^A-Za-z0-9_]', '_', val)
                    b = parent.createNode('blast', 'blast_{}'.format(safe_val))
                    b.setInput(0, current)
                    b.parm('group').set('@{}="{}"'.format(
                        split_attr, val.replace('"', '\\"')))
                    b.parm('negate').set(1)
                    blast_nodes.append(b)
                    new_nodes.append(b)
                merge = parent.createNode('merge', 'merge_variants')
                for i, b in enumerate(blast_nodes):
                    merge.setInput(i, b)
                current = merge
                new_nodes.append(merge)
                # Normalise variant identity to 'name' so it survives
                # attribdelete (fbx* gets stripped; 'name' does not) and
                # the instance chain can find it for any source format.
                if split_attr != 'name':
                    norm = parent.createNode('attribwrangle',
                                             'normalize_variant_name')
                    norm.parm('class').set(1)   # Primitive
                    norm.parm('snippet').set(
                        's@name = s@{};'.format(split_attr))
                    norm.setInput(0, current)
                    current = norm
                    new_nodes.append(norm)

        # attribdelete — FBX strips fbx* attrs; any format strips detail attribs
        if do_attribdel:
            attribdel = parent.createNode('attribdelete', 'clean_attribs')
            attribdel.setInput(0, current)
            if ext == 'fbx':
                attribdel.parm('ptdel').set('fbx*')
                attribdel.parm('primdel').set(
                    'fbx* ^fbx_material_name ^fbx_node_name' if self._split_pieces != 'off'
                    else 'fbx* ^fbx_material_name')
            attribdel.parm('dtldel').set('*')
            current = attribdel
            new_nodes.append(attribdel)

        # material SOP
        material_sop = None
        group_keys   = []
        if do_material:
            material_sop = parent.createNode('material', 'material')
            material_sop.setInput(0, current)
            current = material_sop
            new_nodes.append(material_sop)

            attr_name = None
            if not variant_split and ext != 'vdb':   # a volume has no material groups; probing would cook the whole VDB
                try:
                    geo = material_sop.geometry()
                    # OBJ too: the file SOP writes `usemtl` as shop_materialpath ('/mat/<name>'), never as prim groups
                    preferred = (_model_slot_attrib(entry)
                                 or self._material_assign_attr)
                    fallback  = 'shop_materialpath' if preferred == 'name' else 'name'
                    for attrib in (preferred, fallback):
                        if geo.findPrimAttrib(attrib):
                            attr_name = attrib
                            break
                    if attr_name:
                        # One C++ call — a per-prim Python loop takes tens of
                        # seconds on a city-scale FBX (hundreds of thousands of prims).
                        # Blank and '.' are dropped exactly as usd_baker._slot_values
                        # drops them: an importer can promote the attribute to every
                        # primitive, so unassigned ones would each become a slot.
                        group_keys = sorted({v for v in geo.primStringAttribValues(attr_name)
                                             if v and v != '.'})
                        material_sop.parm('num_materials').set(len(group_keys))
                        for i, val in enumerate(group_keys):
                            gp = material_sop.parm('group{}'.format(i + 1))
                            if gp:
                                # `*?[]` glob even inside the quotes (see _geo_pieces)
                                gp.set('@{}="{}"'.format(attr_name, re.sub(r'([\\"*?\[\]])', r'\\\1', val)))
                    else:
                        prim_groups = [g.name() for g in geo.primGroups()]
                        if prim_groups:
                            group_keys = prim_groups
                            material_sop.parm('num_materials').set(len(group_keys))
                            for i, gname in enumerate(group_keys):
                                gp = material_sop.parm('group{}'.format(i + 1))
                                if gp:
                                    gp.set(gname)
                except Exception:
                    pass

        # matchsize — optional; 'matchsize_autoscale' sets doscale=1
        if matchsize_mode != 'none':
            matchsize = parent.createNode('matchsize', 'matchsize')
            matchsize.setInput(0, current)
            if matchsize_mode == 'matchsize_autoscale':
                _set_parm(matchsize, 'doscale', 1)
            current = matchsize
            new_nodes.append(matchsize)

        # OUT null
        safe_name = _safe_node_name(entry.name)
        out_null = parent.createNode('null', 'OUT_{}'.format(safe_name))
        out_null.setInput(0, current)
        out_null.setDisplayFlag(True)
        out_null.setRenderFlag(True)
        if (ext in ('obj', 'fbx', 'abc') and self._split_pieces != 'off'
                and not rigged):
            branches = self._build_piece_branches(parent, current, safe_name)
            new_nodes.extend(branches)
            if not branches:
                self._note('{} imported whole — no named pieces to split'.format(entry.name))
        new_nodes.append(out_null)   # stays last: callers read new_nodes[-1] as the main OUT

        # Build and assign material network if library provides texture maps
        if material_sop is None:
            return None, new_nodes
        builder = self._get_builder(renderer_name)
        if builder is None:
            return None, new_nodes
        library = entry.library
        if library is None:
            return None, new_nodes

        if is_vdb(entry.metadata.get('file', '')):
            return self._assign_volume_material(entry, parent, material_sop, builder, renderer_name), new_nodes

        texture_files = texture_channels(library.get_asset_files(entry))
        mat_sets = mat_channel_sets(entry)
        if not texture_files and not mat_sets and not force_material:
            self._note('{}: no texture set found — geometry only'.format(entry.name))
            return None, new_nodes
        if not use_absolute:
            texture_files = {k: self._relativize(v) for k, v in texture_files.items()}

        mat_parent = self._resolve_mat_parent(entry.name, parent, append_to_selected=False)

        params = _entry_build_params(entry)
        params.setdefault('bump_mode', self._bump_mode)
        params.setdefault('material_type', self._material_type)
        params.setdefault('uv_mode', entry.metadata.get('uv_mode', self._uv_mode))
        params.setdefault('import_scale', scale)
        if self._should_thin_wall(entry, texture_files):
            params.setdefault('standard_surface', {})['thin_walled'] = 1
        if group_keys and mat_sets:
            # Multi-material model (KB3D-style): one material per group, its
            # texture set matched to the group's material name. A group with
            # no set still gets a correctly-named blank material so the slot
            # numbering stays aligned with the material SOP groups.
            sets_fold = {k.lower(): v for k, v in mat_sets.items()}
            try:
                with hou.InterruptableOperation(
                        'Building {} materials for {}...'.format(
                            len(group_keys), entry.name),
                        open_interrupt_dialog=True) as operation:
                    for i, gkey in enumerate(group_keys):
                        operation.updateProgress(float(i) / len(group_keys))
                        mat_name = gkey.rsplit('/', 1)[-1]
                        tex = dict(mat_sets.get(mat_name)
                                   or sets_fold.get(mat_name.lower()) or {})
                        if not use_absolute:
                            tex = {k: self._relativize(v) for k, v in tex.items()}
                        safe = re.sub(r'[^A-Za-z0-9_]', '_', mat_name)
                        from .libraries import obj_mtl
                        mat_params = obj_mtl.slot_params(entry, mat_name, params)
                        try:
                            per_mat = builder.build_material(safe, tex, mat_params,
                                                             parent=mat_parent)
                        except RendererUnavailableError as err:
                            self._renderer_unavailable = err
                            break
                        if per_mat is None:
                            continue
                        per_path = (material_sop.relativePathTo(per_mat)
                                    if self._mat_path_relative else per_mat.path())
                        mp = material_sop.parm('shop_materialpath{}'.format(i + 1))
                        if mp:
                            mp.set(per_path)
            except hou.OperationInterrupted:
                pass  # cancelled — keep the materials built so far, geometry stays loaded
            return mat_parent, new_nodes
        if group_keys and force_material:
            # One blank material per group so each material ID gets its own network.
            for i, gkey in enumerate(group_keys):
                safe = re.sub(r'[^A-Za-z0-9_]', '_', gkey)
                try:
                    per_mat = builder.build_material(safe, texture_files, params,
                                                     parent=mat_parent)
                except RendererUnavailableError as err:
                    # Renderer missing — keep the loaded geometry, skip materials.
                    self._renderer_unavailable = err
                    break
                if per_mat is None:
                    continue
                per_path = (material_sop.relativePathTo(per_mat)
                            if self._mat_path_relative else per_mat.path())
                mp = material_sop.parm('shop_materialpath{}'.format(i + 1))
                if mp:
                    mp.set(per_path)
            return mat_parent, new_nodes

        try:
            mat_node = builder.build_material(entry.name, texture_files, params,
                                              parent=mat_parent)
        except RendererUnavailableError as err:
            # Renderer missing — keep the loaded geometry, skip the material.
            self._renderer_unavailable = err
            return mat_parent, new_nodes
        if mat_node is None:
            return mat_parent, new_nodes

        mat_path = (material_sop.relativePathTo(mat_node)
                    if self._mat_path_relative else mat_node.path())

        if group_keys:
            for i in range(len(group_keys)):
                mp = material_sop.parm('shop_materialpath{}'.format(i + 1))
                if mp:
                    mp.set(mat_path)
        else:
            material_sop.parm('num_materials').set(1)
            _set_parm(material_sop, 'group1', '')
            mp = material_sop.parm('shop_materialpath1')
            if mp:
                mp.set(mat_path)

        return mat_parent, new_nodes

    def _load_plant_lop(self, entry, vars_data, selected_lod, fbx_paths,
                        net_pwd, renderer_name, use_absolute, compose_only=False):
        """Import a Quixel 3dplant into a LOPs stage.

        Builds one componentgeometry per variant (at *selected_lod*),
        wires them into componentgeometryvariants with a ``geo`` variant
        set, then componentmaterial → componentoutput.  If a fresh cache
        exists and ``_prefer_cached_usd`` is on, references it directly.
        """
        from . import usd_baker
        material_type = _entry_build_params(entry).get('material_type', self._material_type)

        renderer_name = self._lop_material_renderer(renderer_name)

        native_scatter = self._scatter_instances_requested(entry)

        safe_name = _safe_node_name(entry.name)
        asset_dir = entry.folder_path

        # --- Resolve PBR textures for componentmaterial ---
        mat_specs = None
        library = entry.library
        if library is not None:
            tex = texture_channels(library.get_asset_files(entry))
            if not tex and not os.path.splitext(
                    entry.metadata.get('file', ''))[1].lower().startswith('.usd'):
                # every Solaris mode passes here; native USD carries its own materials
                self._note('{}: no texture set found — geometry only'.format(entry.name))
            if tex:
                if not use_absolute:
                    tex = {k: self._relativize(v, allow_spaces=True)
                           for k, v in tex.items()}
                spec = {'name': safe_name, 'textures': tex}
                if self._should_thin_wall(entry, tex):
                    spec['thin_walled'] = True
                mat_specs = [spec]

        # --- Per-format import settings ---
        defaults = _DEFAULT_IMPORT_SETTINGS.get('fbx', _DEFAULT_IMPORT_SETTINGS['fbx'])
        user_settings = self._import_settings.get('fbx', {})
        lop_settings = {
            'scale':        user_settings.get('scale', defaults['scale']),
            'attribdelete': user_settings.get('attribdelete', defaults['attribdelete']),
            'matchsize':    user_settings.get('matchsize', defaults['matchsize']),
        }

        # Per-asset override from preview panel, falls back to global pref
        lop_mode = entry.metadata.get('lop_import_mode', 'auto')
        use_sopcreate = (lop_mode == 'sopcreate'
                         or (lop_mode == 'auto'
                             and self._usd_import_mode == 'sopcreate'))
        force_save    = lop_mode == 'rebuild_usd'
        suppress_save = (lop_mode == 'component_builder'
                         or (lop_mode == 'auto'
                             and self._usd_import_mode == 'component_builder'))
        if native_scatter and use_sopcreate:
            use_sopcreate = False
            suppress_save = True
        use_cache = (lop_mode == 'cached'
                     or (lop_mode == 'auto' and self._prefer_cached_usd
                         and not use_sopcreate and not suppress_save))

        # Resolved cache root — either `$HIP` (pref on) or asset_dir.
        plant_cache_root = self._cache_root(asset_dir)

        final_node = None
        geo_sc = None
        net_before = set(net_pwd.children())
        stale_builder_cache = ''
        incompatible_cache = False
        reuse_requested = lop_mode == 'cached'
        rebake_requested = False
        # --- Lightweight sopcreate LOP (all variants merged inside) ---
        if use_sopcreate:
            rel_fbx = []
            for fbx_path, var_label in fbx_paths:
                resolved = fbx_path if use_absolute else self._relativize(fbx_path, allow_spaces=True)
                rel_fbx.append((resolved, var_label))
            sc = usd_baker.build_sopcreate_plant(
                rel_fbx,
                stage_node=net_pwd,
                import_settings=lop_settings,
                safe_name=safe_name,
            )
            geo_sc = sc
            final_node = self._create_lop_material_chain(
                entry, net_pwd, sc, renderer_name, use_absolute,
                dedicated_matlib=True,
                import_scale=lop_settings['scale'])

        # --- Use cached USD if fresh ---
        elif use_cache:
            # Pick the FIRST candidate with a cache file (preferred root
            # wins). If only the alternate has a cache, prompt the user.
            cached = ''
            came_from_alt = False
            for i, _root in enumerate(self._candidate_cache_roots(asset_dir)):
                cand = usd_baker.find_vars_cache(
                    asset_dir, entry.name, selected_lod, cache_root=_root,
                    renderer=renderer_name, renderer_suffix=self._usd_renderer_suffix)
                if cand:
                    cached = cand
                    came_from_alt = (i > 0)
                    break
            if cached and came_from_alt:
                choice = self._resolve_alt_cache_choice(cached)
                if choice == 'cancel':
                    return
                if choice == 'rebake':
                    rebake_requested = True
                    cached = ''
            incompatible_cache = bool(cached) and not usd_baker.is_current_material_builder(cached, renderer_name, material_type)
            if incompatible_cache and not reuse_requested and usd_baker.can_write_output(cached, plant_cache_root):
                stale_builder_cache = cached
            fresh = (cached and usd_baker.is_fresh_vars(vars_data, selected_lod, cached)
                     and usd_baker.is_current_material_builder(cached, renderer_name, material_type))
            if fresh or (reuse_requested and cached):
                compose_path = (cached if use_absolute
                                else self._relativize(cached, allow_spaces=True))
                final_node = self._make_usd_compose(
                    net_pwd, safe_name, compose_path)

        # --- Build Component Builder chain with all variants ---
        if final_node is None:
            if lop_mode == 'cached' and not cached and not rebake_requested:
                self._note('{}: no cached USD to reference yet — bake it first '
                           '(Auto or Bake USD)'.format(entry.name))
                return
            if force_save or rebake_requested or (incompatible_cache and not reuse_requested):
                save = True
            elif suppress_save:
                save = False
            else:
                save = False
                if self._usd_import_mode == 'bake' or (
                        self._usd_import_mode == 'auto'
                        and os.access(plant_cache_root, os.W_OK)):
                    save = True

            out_path = stale_builder_cache or usd_baker.cache_path_for_vars(
                asset_dir, entry.name, selected_lod,
                cache_root=plant_cache_root, renderer=renderer_name,
                renderer_suffix=self._usd_renderer_suffix)
            if incompatible_cache and not force_save and not reuse_requested:
                save = usd_baker.can_write_output(out_path, plant_cache_root)
            # Relativize variant source paths for file SOPs
            rel_vars = vars_data
            if not use_absolute:
                rel_vars = []
                for var in vars_data:
                    rel_lods = [dict(l, fbx=self._relativize(l['fbx'], allow_spaces=True))
                                for l in var.get('lods', []) if 'fbx' in l]
                    rel_vars.append(dict(var, lods=rel_lods))

            if mat_specs:
                _bldr = self._get_builder(renderer_name)
                if _bldr is not None:
                    _bp = _entry_build_params(entry)
                    _bp.setdefault('bump_mode', self._bump_mode)
                    _bp.setdefault('material_type', self._material_type)
                    _bp.setdefault('uv_mode', entry.metadata.get(
                        'uv_mode', self._uv_mode))
                    for _sp in mat_specs:
                        _sp['builder'] = _bldr
                        _sp.setdefault('params', _bp)

            with _usd_bake_progress(entry) if save else contextlib.nullcontext():
                cached_path, final_node = usd_baker.build_component_with_vars(
                    rel_vars,
                    selected_lod=selected_lod,
                    asset_name=entry.name,
                    stage_node=net_pwd,
                    proxy_reduce_pct=self._proxy_reduce_pct,
                    materials=mat_specs,
                    save_to_disk=save,
                    output_path=out_path,
                    import_settings=lop_settings,
                    renderer=renderer_name,
                )
            if cached_path:
                builder_nodes = set(net_pwd.children()) - net_before
                compose_path = (cached_path if use_absolute
                                else self._relativize(cached_path, allow_spaces=True))
                final_node = self._make_usd_compose(
                    net_pwd, safe_name, compose_path)
                if self._cleanup_after_bake:
                    for n in builder_nodes:
                        n.destroy()

        if final_node is None:
            return

        if compose_only:
            return {'final_node': final_node}

        if entry.metadata.get('create_instances', False):
            if native_scatter:
                variants = [label for _, label in fbx_paths]
                prototypes, proto_pattern = self._explode_lop_geo_variants(
                    net_pwd, final_node, safe_name, variants)
                final_node = self._build_lop_scatter_instances_chain(
                    net_pwd, prototypes, safe_name, proto_pattern)
            else:
                builder = self._instance_chain_builder(entry)
                if geo_sc is not None:
                    final_node = builder(
                        net_pwd, final_node, safe_name,
                        geo_sopcreate=geo_sc)
                else:
                    proto_root = '/{}_proto'.format(safe_name)
                    ev = net_pwd.createNode(
                        'explorevariants', safe_name + '_evariants')
                    ev.setInput(0, final_node)
                    ev.parm('mode').set(0)
                    ev.parm('primpattern').set('/*')
                    ev.parm('variantsetfilter').set('geo')
                    ev.parm('primpath').set(proto_root)
                    final_node = builder(
                        net_pwd, ev, safe_name,
                        proto_include_pattern='{}/*/*'.format(proto_root),
                        n_variants=len(fbx_paths))

        final_node = self._apply_drop_world_pos_lop(net_pwd, final_node)
        try:
            final_node.setDisplayFlag(True)
            final_node.setRenderFlag(True)
        except Exception:
            pass

        _place_new_nodes(net_pwd, net_before, self._drop_pos_in_network(),
                         anchor=final_node, layout=True)

    def _load_plant(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False):
        """Import a Quixel 3dplant: one file SOP per Var → xform → merge → connectivity → OUT."""
        net_pwd = _network_editor_pwd()
        try:
            in_lop = ((self._import_into_active_geo or self._drop_is_viewport)
                      and net_pwd is not None
                      and net_pwd.childTypeCategory() == hou.lopNodeTypeCategory())
        except Exception:
            in_lop = False
        if in_lop:
            self._note(f"{entry.name}: FBX plant assets cannot be dropped into Solaris/LOPs")
            if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                hou.ui.displayMessage(
                    f"'{entry.name}' (FBX plant) cannot be dropped into Solaris / LOPs.\n\n"
                    "FBX, OBJ, and Alembic files are supported in the OBJ / SOP context only.\n"
                    "USD and VDB files can be imported directly into Solaris.",
                    severity=hou.severityType.Warning,
                    title="Context Mismatch"
                )
            return

        selected_lod = entry.metadata.get('selected_lod', 0)
        vars_data    = entry.metadata.get('vars', [])

        # Build list of (fbx_path, var_label) for the selected LOD
        fbx_paths = []
        for var in vars_data:
            lod_map = {l['lod']: l['fbx'] for l in var.get('lods', [])}
            fbx = lod_map.get(selected_lod)
            if fbx is None and var.get('lods'):
                fbx = min(var['lods'], key=lambda l: l['lod'])['fbx']
            if fbx:
                fbx_paths.append((fbx, 'Var{}'.format(var.get('var', 1))))

        if not fbx_paths:
            if entry.metadata.get('file'):
                import copy
                entry_copy = copy.copy(entry)
                entry_copy.metadata = dict(entry.metadata)
                entry_copy.metadata.pop('vars', None)
                self._load_model(entry_copy, renderer_name, use_absolute=use_absolute)
            else:
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                    hou.ui.displayMessage(
                        'No FBX files found for "{}".'.format(entry.name),
                        severity=hou.severityType.Warning,
                    )
            return

        safe_name = _safe_node_name(entry.name)

        fmt_settings    = {**_DEFAULT_IMPORT_SETTINGS['fbx'], **self._import_settings.get('fbx', {})}
        scale           = fmt_settings.get('scale', 0.01)
        do_attribdel    = fmt_settings.get('attribdelete', True)
        matchsize_mode  = fmt_settings.get('matchsize', 'none')
        do_material     = fmt_settings.get('material_sop', False)
        force_material  = entry.metadata.pop('_force_material', False)
        do_material     = do_material or force_material

        with hou.undos.group('SoulAssetLib: Import Plant'):
            # Determine geo network parent
            if (self._import_into_active_geo and net_pwd is not None
                    and net_pwd.childTypeCategory() == hou.sopNodeTypeCategory()):
                parent = net_pwd
            else:
                obj = hou.node('/obj')
                parent = obj.createNode('geo', safe_name, run_init_scripts=True)
                self._apply_renderer_obj_properties(parent, renderer_name)
                obj_drop_pos = self._drop_pos_in_network()
                _place_new_obj_node(obj, parent, drop_pos=obj_drop_pos)
                self._apply_drop_world_pos(parent)

            existing_children = list(parent.children())
            all_new_sops = []

            # Per-Var: file [→ xform]
            tail_nodes = []
            file_nodes = []
            for fbx_path, var_label in fbx_paths:
                resolved = fbx_path if use_absolute else self._relativize(fbx_path)
                file_node = parent.createNode('file', '{}_{}'.format(safe_name, var_label))
                file_node.parm('file').set(resolved)
                all_new_sops.append(file_node)
                file_nodes.append(file_node)

                if self._simple_import:
                    tail_nodes.append(file_node)
                else:
                    xform = parent.createNode('xform', 'scale_{}'.format(var_label))
                    xform.setInput(0, file_node)
                    xform.parm('scale').set(scale)
                    all_new_sops.append(xform)
                    tail_nodes.append(xform)

            # Merge all Vars
            if len(tail_nodes) > 1:
                merge = parent.createNode('merge', 'merge_variants')
                for i, tn in enumerate(tail_nodes):
                    merge.setInput(i, tn)
                all_new_sops.append(merge)
                current = merge
            else:
                current = tail_nodes[0]

            if self._simple_import:
                current.setDisplayFlag(True)
                current.setRenderFlag(True)
                parent.layoutChildren(tuple(all_new_sops))
                if existing_children:
                    try:
                        max_x = max(n.position().x() for n in existing_children)
                        min_new_x = min(n.position().x() for n in all_new_sops)
                        shift = (max_x + 2.0) - min_new_x
                        for n in all_new_sops:
                            p = n.position()
                            n.setPosition(hou.Vector2(p.x() + shift, p.y()))
                    except Exception:
                        pass
                return

            # Attrib delete — strips fbx* attrs and detail attribs
            if do_attribdel:
                attribdel = parent.createNode('attribdelete', 'clean_attribs')
                attribdel.setInput(0, current)
                attribdel.parm('ptdel').set('fbx*')
                attribdel.parm('vtxdel').set('Cd')
                attribdel.parm('primdel').set('fbx*')
                attribdel.parm('dtldel').set('*')
                current = attribdel
                all_new_sops.append(attribdel)

            # Optional material SOP — only if a material can be built
            mat_parent = None
            builder = self._get_builder(renderer_name)
            if do_material and builder and entry.library:
                texture_files = texture_channels(entry.library.get_asset_files(entry))
                if not texture_files:
                    self._note('{}: no texture set found — geometry only'.format(entry.name))
                if texture_files:
                    if not use_absolute:
                        texture_files = {k: self._relativize(v) for k, v in texture_files.items()}
                    params = _entry_build_params(entry)
                    params.setdefault('bump_mode', self._bump_mode)
                    params.setdefault('material_type', self._material_type)
                    params.setdefault('uv_mode', entry.metadata.get('uv_mode', self._uv_mode))
                    params.setdefault('import_scale', scale)
                    if self._should_thin_wall(entry, texture_files):
                        params.setdefault('standard_surface', {})['thin_walled'] = 1

                    mat_parent = self._resolve_mat_parent(entry.name, parent, append_to_selected=False)

                    try:
                        mat_node = builder.build_material(entry.name, texture_files, params,
                                                          parent=mat_parent)
                    except RendererUnavailableError as err:
                        # Renderer missing — keep the loaded plant geometry, skip material.
                        self._renderer_unavailable = err
                        mat_node = None
                    if mat_node:
                        material_sop = parent.createNode('material', 'material')
                        material_sop.setInput(0, current)
                        material_sop.parm('num_materials').set(1)
                        mp = material_sop.parm('shop_materialpath1')
                        if mp:
                            mat_path = (material_sop.relativePathTo(mat_node)
                                        if self._mat_path_relative else mat_node.path())
                            mp.set(mat_path)
                        all_new_sops.append(material_sop)
                        current = material_sop

            # Match Size (optional, from FBX preferences)
            if matchsize_mode != 'none':
                matchsize = parent.createNode('matchsize', 'matchsize')
                matchsize.setInput(0, current)
                if matchsize_mode == 'matchsize_autoscale':
                    _set_parm(matchsize, 'doscale', 1)
                current = matchsize
                all_new_sops.append(matchsize)

            # OUT null — Quixel plant File SOP imports each variant's FBX
            # with its own `name` prim attribute (e.g. `_1yg3_Var1_LOD0`)
            # which survives through the chain, so no connectivity SOP is
            # needed: downstream consumers (e.g. the Create Instances chain
            # via attribwrangle_normalize_variant) pick up variants by name.
            out_null = parent.createNode('null', 'OUT_{}'.format(safe_name))
            out_null.setInput(0, current)
            out_null.setDisplayFlag(True)
            out_null.setRenderFlag(True)
            all_new_sops.append(out_null)

            # Instance chain — opt-in via the preview-panel "Create Instances"
            # toggle. Plant's existing connectivity already wrote `i@class`
            # per variant, so the normaliser will alias class → variant
            # without inserting another connectivity SOP.
            if entry.metadata.get('create_instances', False):
                self._build_instance_chain(parent, all_new_sops[0], out_null,
                                           entry.asset_type, all_new_sops)

            sop_drop_pos = self._drop_pos_in_network() if parent is net_pwd else None
            _place_new_nodes(parent, existing_children, sop_drop_pos,
                             anchor=all_new_sops[0], layout=True, nodes=all_new_sops)

            # Position matnet above the first file node
            if mat_parent and self._matnet_placement in ('sop', 'current'):
                try:
                    anchor_pos = all_new_sops[0].position()
                    mat_parent.setPosition(hou.Vector2(anchor_pos.x(), anchor_pos.y() + 1.0))
                except Exception:
                    pass

    def _load_usd_plant_lop(self, entry, usd_vars, safe_name, net_pwd, use_absolute,
                            compose_only=False):
        """Import a multi-variant USD plant into a LOPs stage.

        Creates a single reference::2.0 with one filepath/primpath entry per
        variant so all variants land in one node under controlled prim paths
        (/{safe_name}_Var_A, _Var_B, …).  Sublayer cannot be used here because
        the native prim names inside Megascan USD files are inconsistent across
        variants — reference with explicit primpath is the only way to get a
        stable wildcard for the instancer collection.
        """
        usd_name = _usd_safe_name(safe_name)
        valid = [(v.get('var', 'Var'),
                  v['file'] if use_absolute else self._relativize(v['file'], allow_spaces=True))
                 for v in usd_vars if v.get('file')]
        if not valid:
            return

        net_before = set(net_pwd.children())

        ref = net_pwd.createNode('reference', usd_name)
        ref.parm('num_files').set(len(valid))
        for i, (label, resolved) in enumerate(valid, start=1):
            ref.parm('primpath{}'.format(i)).set(
                '/{}_Var_{}'.format(usd_name, label))
            ref.parm('filepath{}'.format(i)).set(resolved)

        if compose_only:
            return {'final_node': ref}

        terminal = ref
        if entry.metadata.get('create_instances', False):
            if self._scatter_instances_requested(entry):
                terminal = self._build_lop_scatter_instances_chain(
                    net_pwd, ref, safe_name,
                    '/{}_Var_*'.format(usd_name))
            else:
                terminal = self._instance_chain_builder(entry)(
                    net_pwd, ref, safe_name,
                    proto_include_pattern='/{}_Var_*'.format(usd_name),
                    n_variants=len(valid))

        terminal = self._apply_drop_world_pos_lop(net_pwd, terminal)
        try:
            terminal.setDisplayFlag(True)
            terminal.setRenderFlag(True)
        except Exception:
            pass

        _place_new_nodes(net_pwd, net_before, self._drop_pos_in_network(),
                         anchor=terminal, layout=True)

    def _load_usd_plant(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False):
        """Import a multi-variant USD plant: usdimport → unpackusd::2.0 per variant → merge → OUT."""
        usd_vars = entry.metadata.get('usd_vars', [])
        if not usd_vars:
            return

        safe_name = _safe_node_name(entry.name)
        net_pwd   = _network_editor_pwd()

        try:
            in_lop = ((self._import_into_active_geo or self._drop_is_viewport)
                      and net_pwd is not None
                      and net_pwd.childTypeCategory() == hou.lopNodeTypeCategory())
        except Exception:
            in_lop = False
        if in_lop:
            with hou.undos.group('SoulAssetLib: Import Plant'):
                self._load_usd_plant_lop(entry, usd_vars, safe_name, net_pwd, use_absolute)
            return

        with hou.undos.group('SoulAssetLib: Import Plant'):
            if self._import_into_active_geo and net_pwd is not None and net_pwd.childTypeCategory() == hou.sopNodeTypeCategory():
                parent = net_pwd
            else:
                obj    = hou.node('/obj')
                parent = obj.createNode('geo', safe_name, run_init_scripts=True)
                self._apply_renderer_obj_properties(parent, renderer_name)
                _place_new_obj_node(obj, parent, drop_pos=self._drop_pos_in_network())

            existing_children = list(parent.children())
            all_new_sops      = []
            tail_nodes        = []

            for var_data in usd_vars:
                label    = var_data.get('var', 'Var')
                raw_path = var_data.get('file', '')
                if not raw_path:
                    continue
                resolved = raw_path if use_absolute else self._relativize(raw_path, allow_spaces=True)
                node_name = '{}_Var_{}'.format(safe_name, label)

                imp = parent.createNode('usdimport', node_name)
                imp.parm('filepath1').set(resolved)
                all_new_sops.append(imp)

                unpack = parent.createNode('unpackusd', node_name + '_unpack')
                unpack.setInput(0, imp)
                all_new_sops.append(unpack)

                stamp = parent.createNode('attribwrangle', node_name + '_name')
                stamp.parm('class').set(1)   # Primitive
                stamp.parm('snippet').set('s@name = "Var_{}";'.format(label))
                stamp.setInput(0, unpack)
                all_new_sops.append(stamp)
                tail_nodes.append(stamp)

            if not tail_nodes:
                return

            if len(tail_nodes) > 1:
                merge = parent.createNode('merge', 'merge_variants')
                for i, tn in enumerate(tail_nodes):
                    merge.setInput(i, tn)
                all_new_sops.append(merge)
                current = merge
            else:
                current = tail_nodes[0]

            out_null = parent.createNode('null', 'OUT_{}'.format(safe_name))
            out_null.setInput(0, current)
            out_null.setDisplayFlag(True)
            out_null.setRenderFlag(True)
            all_new_sops.append(out_null)

            if entry.metadata.get('create_instances', False):
                self._build_instance_chain(parent, all_new_sops[0], out_null,
                                           entry.asset_type, all_new_sops)

            sop_drop_pos = self._drop_pos_in_network() if parent is net_pwd else None
            _place_new_nodes(parent, existing_children, sop_drop_pos,
                             anchor=all_new_sops[0], layout=True)

    def _load_texture(self, entry: AssetEntry, renderer_name: str, use_absolute: bool = False):
        file_path = entry.metadata.get('file', '')
        if not file_path:
            return

        pwd = _network_editor_pwd()
        if globals().get('_is_cop_network', lambda _p: False)(pwd):
            self._load_image_to_cop(pwd, entry, file_path, use_absolute=use_absolute)
            return

        # Old scan/session caches may still label HDRI-folder EXRs as textures.
        # Reuse the environment handler so a Solaris drop can create a dome,
        # while a shader-network drop still creates its texture node as usual.
        from .external_drop import _is_env_image
        if _is_env_image(file_path):
            self._load_hdri(entry, renderer_name, use_absolute=use_absolute)
            return

        tex_in_lop = False
        try:
            if pwd is not None:
                tex_in_lop = (
                    pwd.type().name() == 'materiallibrary'
                    or pwd.childTypeCategory() == hou.lopNodeTypeCategory()
                    or (pwd.parent() is not None
                        and pwd.parent().type().name() == 'materiallibrary')
                )
        except Exception:
            pass
        light_file_path = file_path
        if not use_absolute:
            file_path = self._relativize(file_path, allow_spaces=tex_in_lop)
            light_file_path = self._relativize(light_file_path, allow_spaces=True)

        # If the network editor is inside a material network, create / update a
        # renderer-appropriate texture node there regardless of product code.
        matnet_type = _detect_matnet_context(pwd, renderer_name)
        if matnet_type is not None:
            self._load_texture_to_matnet(entry, file_path, matnet_type, pwd)
            return

        if self._assign_file_to_selected_light(light_file_path):
            return

        hou.ui.displayMessage(
            'No node selected.\n'
            'Select a light node or open a material network first.',
            severity=hou.severityType.Warning,
        )

    def _load_image_to_cop(self, cop_net, entry: AssetEntry, file_path: str, use_absolute: bool = False, target_node=None):
        """Create or configure a file COP node in a COP network (Copernicus or Classic COP2)."""
        if not file_path or cop_net is None:
            return None
        import hou
        resolved = file_path if use_absolute else self._relativize(file_path, allow_spaces=True)
        raw_name = os.path.splitext(os.path.basename(file_path))[0] or (entry.name if entry else 'image')
        safe_name = _safe_node_name(raw_name)
        channel = _detect_channel(entry) if entry is not None else detect_channel_from_path(file_path)

        # Check if dropped onto an existing node with a file parameter
        if target_node is None:
            target_node = getattr(self, '_drop_light_target', None)
        if target_node is None:
            pane = _active_network_editor()
            if pane is not None:
                for for_drop in (False, True):
                    try:
                        pos = pane.cursorPosition(for_drop)
                        target_node = _network_node_at_cursor(pane, pos)
                        if target_node is not None:
                            break
                    except Exception:
                        pass
        if target_node is not None and target_node.parent() == cop_net:
            for pname in ('filename', 'file', 'filename1', 'map'):
                p = target_node.parm(pname)
                if p is not None:
                    p.set(resolved)
                    _configure_cop_file_node(target_node, channel=channel, file_path=file_path)
                    return target_node

        with hou.undos.group('SoulAssetLib: Import Image to COP'):
            # If in /img (CopNet container) and not inside a copnet, create a copnet if needed
            with contextlib.suppress(Exception):
                if cop_net.childTypeCategory().name() == 'CopNet':
                    cop_net = cop_net.createNode('copnet', safe_name)
                    drop_pos = self._drop_pos_in_network()
                    if drop_pos is not None:
                        cop_net.setPosition(drop_pos)

            node = cop_net.createNode('file', safe_name)
            for pname in ('filename', 'file', 'filename1'):
                p = node.parm(pname)
                if p is not None:
                    p.set(resolved)
                    break

            if node.parm('singleimage') is not None:
                with contextlib.suppress(Exception):
                    node.parm('singleimage').set(1)

            _configure_cop_file_node(node, channel=channel, file_path=file_path)

            drop_pos = self._drop_pos_in_network()
            if drop_pos is not None:
                with contextlib.suppress(Exception):
                    node.setPosition(drop_pos)
            else:
                with contextlib.suppress(Exception):
                    node.moveToGoodPosition()

            return node

    def _assign_file_to_selected_light(self, file_path: str) -> bool:
        selected = hou.selectedNodes()
        if not selected:
            return False

        target = selected[0]
        ne_pwd = _network_editor_pwd()
        if ne_pwd is not None and target.parent() != ne_pwd:
            return False

        node_type = target.type().name()

        if node_type.startswith('hlight'):
            light_type = target.parm('light_type')
            tex_parm = target.parm('light_texture')
            if tex_parm is not None:
                if light_type is not None:
                    light_type.set(2)
                tex_parm.set(file_path)
                return True
            return False

        if node_type == 'envlight':
            p = target.parm('env_map')
            if p is not None:
                p.set(file_path)
                return True
            return False

        if node_type.startswith('light::'):
            light_type = target.parm('lighttype')
            tex_parm = target.parm('xn__inputstexturefile_r3ah')
            if tex_parm is not None:
                if light_type is not None:
                    light_type.set(4)
                tex_parm.set(file_path)
                return True
            return False

        if node_type.startswith('domelight'):
            p = target.parm('xn__inputstexturefile_r3ah')
            if p is not None:
                p.set(file_path)
                return True
            return False

        return False

    # ------------------------------------------------------------------
    # Texture → matnet helpers
    # ------------------------------------------------------------------

    def _tex_node_types(self, matnet_type: str) -> tuple:
        """Tuple of texture node type names recognised for a given matnet type."""
        if matnet_type == 'karma':
            return ('mtlximage', 'kma_hextiled_texture', 'kma_hextiled_triplanar')
        return ()

    def _tex_node_type_for(self, matnet_type: str, is_data: bool,
                            entry: 'AssetEntry | None' = None) -> str:
        """Specific node type to create for a texture channel."""
        if matnet_type == 'karma':
            return 'mtlximage'
        return ''

    def _set_tex_file(self, node, matnet_type: str, file_path: str, is_data: bool,
                      set_colorspace: bool = True, channel: str = ''):
        """Set the file path on a texture node, and its signature / colour space when creating one."""
        # an update retargets an existing node, so a hand-chosen colour space must survive it
        if matnet_type == 'karma':
            p_file = node.parm('file') or node.parm('filename')
            if p_file is not None:
                p_file.set(file_path)
            is_kma = node.type().name().startswith('kma_')
            if is_kma:
                if set_colorspace and node.parm('sourceColorSpace') is not None:
                    _set_parm(node, 'sourceColorSpace', 'raw' if is_data else 'sRGB')
                p_sig = node.parm('signature')
                if p_sig is not None:
                    is_norm = (is_normal_channel(channel, file_path)
                               or (is_data and any(k in node.name().lower() for k in ('normal', 'nor'))))
                    if is_norm:
                        p_sig.set('normals')
            else:
                sig, cs = mtlx_image_config(channel, file_path)
                if is_data and cs != 'Raw':
                    cs = 'Raw'
                if set_colorspace:
                    if node.parm('signature') is not None:
                        _set_parm(node, 'signature', sig)
                    if node.parm('filecolorspace') is not None:
                        _set_parm(node, 'filecolorspace', cs)
                    elif node.parm('sourceColorSpace') is not None:
                        _set_parm(node, 'sourceColorSpace', 'raw' if is_data else 'sRGB')

    def _load_texture_to_matnet(self, entry: AssetEntry, file_path: str,
                                 matnet_type: str, pwd):
        """Create a texture node inside the active matnet, or update selected ones.

        - No matching nodes selected  → create a new node at the network cursor.
        - 1 matching node selected    → update its file path silently.
        - 2+ matching nodes selected  → ask for confirmation, then update all.
        """
        try:
            channel  = _detect_channel(entry)
            is_data  = _is_data_channel(channel, file_path)
            valid_types = self._tex_node_types(matnet_type)

            # Collect selected texture nodes that live inside the current network
            selected = hou.selectedNodes()
            matching = [
                n for n in selected
                if n.type().name() in valid_types and n.parent() == pwd
            ]

            if matching:
                if len(matching) > 1:
                    choice = hou.ui.displayMessage(
                        'Update file path on {} selected texture nodes?'.format(len(matching)),
                        buttons=('Update All', 'Cancel'),
                        severity=hou.severityType.Message,
                        default_choice=1,
                        close_choice=1,
                    )
                    if choice != 0:
                        return
                safe_name = _safe_node_name(entry.name)
                with hou.undos.group('SoulAssetLib: Update Texture Nodes'):
                    for node in matching:
                        self._set_tex_file(node, matnet_type, file_path, is_data,
                                           set_colorspace=False)
                        with contextlib.suppress(Exception):
                            node.setName(safe_name, unique_name=True)
                return

            # Create a new node
            node_type = self._tex_node_type_for(matnet_type, is_data, entry)
            if not node_type:
                return
            safe_name = _safe_node_name(entry.name)
            with hou.undos.group('SoulAssetLib: Import Texture'):
                tex_node  = pwd.createNode(node_type, safe_name)
                self._set_tex_file(tex_node, matnet_type, file_path, is_data, channel=channel)

                # Re-apply the name. Some plugins (like Octane) have parameter callbacks
                # that automatically rename the node to match the texture filename when
                # the file path is set. This ensures our asset name survives.
                with contextlib.suppress(Exception):
                    tex_node.setName(safe_name, unique_name=True)

                # Prefer the drop-cursor position when available; otherwise fall
                # back to the centre of the visible network area so the new node
                # is always in view.
                try:
                    pane = _active_network_editor()
                    drop_pos = self._drop_pos_in_network()
                    if drop_pos is not None:
                        tex_node.setPosition(drop_pos)
                    elif pane is not None:
                        c = pane.visibleBounds().center()
                        tex_node.setPosition(hou.Vector2(c[0], c[1]))
                except Exception:
                    pass

                if node_type == 'mtlximage' and is_normal_channel(channel, file_path):
                    _attach_mtlx_normalmap(pwd, tex_node)

        except Exception as e:
            hou.ui.displayMessage(
                'Failed to create texture node for "{}":\n{}'.format(entry.name, e),
                severity=hou.severityType.Error,
            )

    def _lop_material_renderer(self, renderer_name):
        return 'MaterialX' if self._prefer_mtlx_builder else renderer_name

    def _get_builder(self, renderer_name: str):
        if renderer_name == 'MaterialX':
            from .renderers.karma import KarmaBuilder
            return KarmaBuilder(pure_mtlx=True)
        builder = self._builders.get(renderer_name)
        if builder is None and renderer_name.lower() == 'karma':
            from .renderers.karma import KarmaBuilder
            builder = KarmaBuilder()
            self._builders['Karma'] = builder
        if builder is None:
            self._note("Renderer '{}' is not registered — materials skipped".format(renderer_name))
        return builder

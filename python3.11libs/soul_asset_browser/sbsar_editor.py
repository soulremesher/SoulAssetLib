"""Dedicated floating SBSAR Editor & Live Preview window.

Allows users to tweak exposed Substance parameters outside the narrow side
Inspector, inspect a live 1K PBR surface/2D channels as parameters change,
and bake final full-res PBR maps into the asset folder.
"""

from __future__ import annotations

import json
import math
import os
import queue
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import threading

try:
    from PySide6.QtCore import Qt, QEvent, QPoint, QRect, QSize, QTimer, Signal, QObject
    from PySide6.QtGui import QColor, QImage, QMatrix4x4, QPainter, QPixmap, QSurfaceFormat, QVector3D
    from PySide6.QtWidgets import (
        QCheckBox, QColorDialog, QDialog, QDoubleSpinBox, QFrame, QGridLayout,
        QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy,
        QSlider, QSpinBox, QSplitter, QVBoxLayout, QWidget,
    )
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtCore import Qt, QEvent, QPoint, QRect, QSize, QTimer, Signal, QObject
    from PySide2.QtGui import QColor, QImage, QMatrix4x4, QPainter, QPixmap, QSurfaceFormat, QVector3D
    from PySide2.QtWidgets import (
        QCheckBox, QColorDialog, QDialog, QDoubleSpinBox, QFrame, QGridLayout,
        QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy,
        QSlider, QSpinBox, QSplitter, QVBoxLayout, QWidget,
    )
    _PYSIDE6 = False

try:
    if _PYSIDE6:
        from PySide6.QtOpenGLWidgets import QOpenGLWidget
        from PySide6.QtOpenGL import (
            QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture,
            QOpenGLVertexArrayObject,
        )
        try:
            from shiboken6 import VoidPtr as _VoidPtr
            _EBO_ZERO = _VoidPtr(0)
        except Exception:
            _EBO_ZERO = 0
        _HAS_OPENGL = True
    else:
        _HAS_OPENGL = False
except Exception:
    QOpenGLWidget = None
    _HAS_OPENGL = False

try:
    import numpy as _np
    _HAS_NUMPY = True
except Exception:
    _np = None
    _HAS_NUMPY = False

from .polyhaven_paths import PREFERRED_MAP_CHOICES
from .sbsar_meshes import SURFACE_CHOICES as _SURFACE_CHOICES, build_mesh as _build_preview_mesh
from .theme import theme
from .ui_widgets import FitComboBox


_PREVIEW_RES_PX = 1024
_PREVIEW_RES_CHOICES = (256, 512, 1024)
_ENV_CHOICES = (
    (0, 'Studio Softbox'),
    (1, 'Studio Tomoco'),
    (2, 'Warm Sunset'),
    (3, 'Overcast Sky'),
    (4, 'Showroom'),
    (5, 'Dark Rim'),
)
_PREVIEW_CHANNELS = ['basecolor', 'normal', 'roughness', 'metalness', 'ao', 'displacement', 'emissive', 'opacity']
_CHANNEL_DISPLAY = {
    'basecolor': 'Base Color',
    'normal': 'Normal',
    'roughness': 'Roughness',
    'metalness': 'Metalness',
    'displacement': 'Height',
    'ao': 'AO',
    'emissive': 'Emissive',
    'opacity': 'Opacity',
    'arm': 'ARM',
}


def _norm_p(path: str) -> str:
    return os.path.normcase(os.path.abspath(path)) if path else ''


def _qimage_to_float_rgb(path: str) -> '_np.ndarray | None':
    if not _HAS_NUMPY or not path or not os.path.isfile(path):
        return None
    img = QImage(path)
    if img.isNull():
        return None
    fmt = QImage.Format.Format_RGB888 if _PYSIDE6 else QImage.Format_RGB888
    if img.format() != fmt:
        img = img.convertToFormat(fmt)
    w, h = img.width(), img.height()
    bpl = img.bytesPerLine()
    ptr = img.constBits()
    arr = _np.frombuffer(ptr, dtype=_np.uint8, count=h * bpl).reshape((h, bpl))
    rgb = arr[:, :w * 3].reshape((h, w, 3))
    return rgb.astype(_np.float32) * (1.0 / 255.0)


def _sample_tex_uv(tex, ix, iy):
    return tex[iy, ix]


def _make_uv_grid(size: int, tiling: float, disp_arr=None, vx=None, vy=None):
    coords = _np.linspace(0.0, tiling, size, endpoint=False, dtype=_np.float32)
    uu = _np.broadcast_to(coords[None, :], (size, size)).copy()
    vv = _np.broadcast_to(coords[:, None], (size, size)).copy()
    if disp_arr is not None and vx is not None and vy is not None:
        dh, dw = disp_arr.shape[:2]
        dx0 = (_np.mod(uu, 1.0) * (dw - 1)).astype(_np.int32)
        dy0 = (_np.mod(vv, 1.0) * (dh - 1)).astype(_np.int32)
        h0 = disp_arr[dy0, dx0, 0]
        # Subtle parallax relief so deep cracks/grout show physical depth
        parallax = _np.float32(0.018 * tiling)
        uu = uu + vx * (h0 - 0.5) * parallax
        vv = vv - vy * (h0 - 0.5) * parallax
    return uu, vv


def _studio_ibl(rx, ry, rz, rough, lx: float = 0.0, ly: float = 0.0):
    """Rotatable architectural HDR studio environment with continuous roughness filtering."""
    # Rotate reflection vector gently by dragged light yaw/pitch so studio rig orbits smoothly
    ay = -lx * 0.85
    ax = ly * 0.55
    cy, sy = math.cos(ay), math.sin(ay)
    cx, sx = math.cos(ax), math.sin(ax)
    rx1 = rx * cy + rz * sy
    rz1 = -rx * sy + rz * cy
    ry2 = ry * cx - rz1 * sx
    rz2 = ry * sx + rz1 * cx

    r2 = rough * rough
    s = 0.06 + 0.72 * r2
    att = 1.0 / (1.0 + 3.2 * r2)
    front = _np.clip((rz2 + 0.15) / 0.55, 0.0, 1.0)

    # Overhead main diffuser softbox (slightly above center, soft rectangular falloff)
    ov = _np.exp(-((rx1 / (0.48 + s)) ** 2 + ((ry2 - 0.52) / (0.24 + s * 0.8)) ** 2)) * front * (1.75 * att)
    # Warm architectural key panel (right-upper angle)
    kp = _np.exp(-(((rx1 - 0.58) / (0.24 + s)) ** 2 + ((ry2 - 0.16) / (0.34 + s)) ** 2)) * front * (2.15 * att)
    # Cool architectural window fill (left side)
    cf = _np.exp(-(((rx1 + 0.62) / (0.26 + s)) ** 2 + ((ry2 + 0.04) / (0.42 + s)) ** 2)) * front * (1.45 * att)
    # Subtle horizon rim accent
    rim = _np.exp(-(((ry2 + 0.05) / (0.12 + s * 0.5)) ** 2)) * (1.0 - front * 0.5) * (0.45 * att)

    # Neutral dark cyclorama studio dome + subtle warm floor bounce
    up_t = _np.clip(ry2 * 0.5 + 0.5, 0.0, 1.0)
    flr_t = _np.clip((-ry2 - 0.10) / 0.45, 0.0, 1.0)
    env = _np.empty(rx.shape + (3,), dtype=_np.float32)
    env[..., 0] = 0.045 + 0.145 * up_t + 0.045 * flr_t + ov * 1.04 + kp * 1.12 + cf * 0.72 + rim * 0.90
    env[..., 1] = 0.048 + 0.152 * up_t + 0.042 * flr_t + ov * 1.00 + kp * 0.97 + cf * 0.88 + rim * 0.94
    env[..., 2] = 0.056 + 0.175 * up_t + 0.038 * flr_t + ov * 0.95 + kp * 0.82 + cf * 1.18 + rim * 1.06
    return env


def _env_brdf_approx_np(rough, ndotv):
    """Lazarov/Karis analytical GGX split-sum DFG approximation."""
    r0 = -1.0 * rough + 1.0
    r1 = -0.0275 * rough + 0.0425
    r2 = -0.572 * rough + 1.04
    r3 = 0.022 * rough - 0.04
    a004 = _np.minimum(r0 * r0, _np.exp2(-9.28 * ndotv)) * r0 + r1
    return -1.04 * a004 + r2, 1.04 * a004 + r3


def _aces_filmic(x):
    """Stephen Hill RRT+ODT ACES Filmic tone mapping (preserves metallic & wood saturation)."""
    r, g, b = x[..., 0], x[..., 1], x[..., 2]
    # ACESInputMat (sRGB -> AP1)
    ar = 0.59719 * r + 0.35458 * g + 0.04823 * b
    ag = 0.07600 * r + 0.90834 * g + 0.01566 * b
    ab = 0.02840 * r + 0.13383 * g + 0.83777 * b
    # RRTAndODTFit
    ar = (ar * (ar + 0.0245786) - 0.000090537) / _np.maximum(1e-5, ar * (0.983729 * ar + 0.4329510) + 0.238081)
    ag = (ag * (ag + 0.0245786) - 0.000090537) / _np.maximum(1e-5, ag * (0.983729 * ag + 0.4329510) + 0.238081)
    ab = (ab * (ab + 0.0245786) - 0.000090537) / _np.maximum(1e-5, ab * (0.983729 * ab + 0.4329510) + 0.238081)
    # ACESOutputMat (AP1 -> sRGB)
    out = _np.empty_like(x)
    out[..., 0] = _np.clip(1.60475 * ar - 0.53108 * ag - 0.07367 * ab, 0.0, 1.0)
    out[..., 1] = _np.clip(-0.10208 * ar + 1.10813 * ag - 0.00605 * ab, 0.0, 1.0)
    out[..., 2] = _np.clip(-0.00327 * ar - 0.07276 * ag + 1.07602 * ab, 0.0, 1.0)
    return out


def _linear_to_srgb_np(x):
    return _np.where(x <= 0.0031308, x * 12.92, 1.055 * _np.power(_np.maximum(x, 0.0), 1.0 / 2.4) - 0.055)


def render_flat_material_qimage(
    tex_arrays: dict,
    light_yaw: float = 0.45,
    light_pitch: float = 0.55,
    tiling: float = 1.0,
    max_size: int = 1024,
    flip_normal_y: bool = False,
) -> QImage:
    """Render a studio-lit flat PBR material composite combining all available maps."""
    if not _HAS_NUMPY or not tex_arrays:
        return QImage()

    first_arr = next(iter(tex_arrays.values()))
    size = max(128, min(int(max_size), int(max(first_arr.shape[0], first_arr.shape[1]))))
    tiling = max(1.0, float(tiling))

    # True perspective camera ray from fragment (x: -1..1, y: +1..-1) toward camera (0, 0, +Z)
    lin = _np.linspace(-0.42, 0.42, size, dtype=_np.float32)
    vx0 = _np.broadcast_to(-lin[None, :], (size, size))
    vy0 = _np.broadcast_to(lin[:, None], (size, size))
    vz0 = _np.full((size, size), 1.65, dtype=_np.float32)
    vlen = _np.sqrt(vx0 * vx0 + vy0 * vy0 + vz0 * vz0)
    vx = vx0 / vlen
    vy = vy0 / vlen
    vz = vz0 / vlen

    disp_arr = tex_arrays.get('displacement')
    uu, vv = _make_uv_grid(size, tiling, disp_arr=disp_arr, vx=vx, vy=vy)

    def _samp(arr):
        h, w = arr.shape[:2]
        ix = (_np.mod(uu, 1.0) * (w - 1)).astype(_np.int32)
        iy = (_np.mod(vv, 1.0) * (h - 1)).astype(_np.int32)
        return _sample_tex_uv(arr, ix, iy)

    bc_arr = tex_arrays.get('basecolor')
    if bc_arr is not None:
        albedo = _np.power(_np.clip(_samp(bc_arr), 0.0, 1.0), 2.2)
    else:
        albedo = _np.full((size, size, 3), 0.35, dtype=_np.float32)

    nrm_arr = tex_arrays.get('normal')
    if nrm_arr is not None:
        nrm_samp = _samp(nrm_arr) * 2.0 - 1.0
        wx = nrm_samp[..., 0]
        wy = -nrm_samp[..., 1] if flip_normal_y else nrm_samp[..., 1]
        wz = _np.maximum(0.05, nrm_samp[..., 2])
        wlen = _np.sqrt(_np.maximum(1e-6, wx * wx + wy * wy + wz * wz))
        wx = wx / wlen
        wy = wy / wlen
        wz = wz / wlen
    elif disp_arr is not None:
        hmap = _samp(disp_arr)[..., 0]
        gx = _np.roll(hmap, -1, axis=1) - _np.roll(hmap, 1, axis=1)
        gy = _np.roll(hmap, 1, axis=0) - _np.roll(hmap, -1, axis=0)
        strength = _np.float32(4.0)
        wx = -gx * strength
        wy = -gy * strength
        wz = _np.ones_like(wx)
        wlen = _np.sqrt(wx * wx + wy * wy + wz * wz)
        wx /= wlen
        wy /= wlen
        wz /= wlen
    else:
        wx = _np.zeros((size, size), dtype=_np.float32)
        wy = _np.zeros((size, size), dtype=_np.float32)
        wz = _np.ones((size, size), dtype=_np.float32)

    rough_arr = tex_arrays.get('roughness')
    if rough_arr is not None:
        rough = _np.clip(_samp(rough_arr)[..., 0], 0.04, 1.0)
    else:
        rough = _np.full((size, size), 0.45, dtype=_np.float32)

    metal_arr = tex_arrays.get('metalness')
    if metal_arr is not None:
        metal = _np.clip(_samp(metal_arr)[..., 0], 0.0, 1.0)
    else:
        metal = _np.zeros((size, size), dtype=_np.float32)

    ao_arr = tex_arrays.get('ao')
    if ao_arr is not None:
        ao = _np.clip(_samp(ao_arr)[..., 0], 0.0, 1.0)
    elif disp_arr is not None:
        hmap_c = _samp(disp_arr)[..., 0]
        ao = _np.clip(0.72 + 0.35 * hmap_c, 0.45, 1.0)
    else:
        ao = _np.ones((size, size), dtype=_np.float32)

    ndotv = _np.maximum(0.02, wx * vx + wy * vy + wz * vz)
    f0 = 0.04 * (1.0 - metal[..., None]) + albedo * metal[..., None]
    diff_albedo = albedo * (1.0 - metal[..., None])

    # Multi-scattering GGX energy compensation (Turquin / Lazarov)
    dfg_x, dfg_y = _env_brdf_approx_np(rough, ndotv)
    ess = _np.maximum(0.05, dfg_x + dfg_y)
    ems = _np.clip(1.0 - ess, 0.0, 1.0)
    energy_comp = 1.0 + f0 * (1.0 / ess[..., None] - 1.0)
    fss_ess = f0 * dfg_x[..., None] + dfg_y[..., None]
    favg = f0 + (1.0 - f0) * (1.0 / 21.0)
    fms = (fss_ess * favg) / _np.maximum(1e-4, 1.0 - ems[..., None] * favg)

    a = _np.maximum(_np.float32(0.0016), rough * rough)
    a2 = a * a
    k = ((rough + 1.0) ** 2) * 0.125

    def _cook_torrance(lx, ly, lz, lcol_rgb):
        llen = math.sqrt(lx * lx + ly * ly + lz * lz)
        lx, ly, lz = lx / llen, ly / llen, lz / llen
        ndotl = _np.maximum(0.0, wx * lx + wy * ly + wz * lz)
        hx = vx + lx
        hy = vy + ly
        hz = vz + lz
        hlen = _np.sqrt(_np.maximum(1e-6, hx * hx + hy * hy + hz * hz))
        hx /= hlen
        hy /= hlen
        hz /= hlen
        ndoth = _np.maximum(0.0, wx * hx + wy * hy + wz * hz)
        vdoth = _np.maximum(0.0, vx * hx + vy * hy + vz * hz)

        denom = ndoth * ndoth * (a2 - 1.0) + 1.0
        ndf = a2 / _np.maximum(1e-5, math.pi * denom * denom)
        gv = ndotv / (ndotv * (1.0 - k) + k)
        gl = ndotl / (ndotl * (1.0 - k) + k)
        geom = gv * gl
        fres = f0 + (1.0 - f0) * ((1.0 - vdoth) ** 5)[..., None]
        spec = (ndf[..., None] * geom[..., None] * fres * energy_comp) / _np.maximum(0.04, 4.0 * ndotv * ndotl)[..., None]
        kd = (1.0 - fres) * (1.0 - metal[..., None])
        diff = kd * diff_albedo * (1.0 / math.pi)
        return (diff + spec) * ndotl[..., None] * _np.array(lcol_rgb, dtype=_np.float32)[None, None, :]

    # Broad directional movable studio key light + raking cool fill (no spotlight blob on top)
    spot_x = math.sin(light_yaw) * 0.85
    spot_y = math.sin(light_pitch) * 0.85
    direct = _cook_torrance(spot_x * 1.75, spot_y * 1.75, 1.15, (2.15, 2.04, 1.92))
    direct += _cook_torrance(-spot_x * 0.8 - 0.45, -spot_y * 0.5 + 0.35, 0.75, (0.68, 0.80, 1.05))
    color = direct * (0.28 + 0.72 * ao[..., None])

    # Rotatable Studio HDR IBL with Lagarde Specular AO & Horizon Fade
    rx = 2.0 * ndotv * wx - vx
    ry = 2.0 * ndotv * wy - vy
    rz = 2.0 * ndotv * wz - vz
    env_spec = _studio_ibl(rx, ry, rz, rough, spot_x, spot_y)
    env_diff = _studio_ibl(wx, wy, wz, _np.ones_like(rough), spot_x, spot_y)

    spec_ao = _np.clip(_np.power(_np.maximum(1e-4, ndotv + ao), _np.exp2(-16.0 * rough - 1.0)) - 1.0 + ao, 0.0, 1.0)[..., None]
    horizon = _np.clip(1.0 + rz, 0.0, 1.0)
    horizon = (horizon * horizon)[..., None]
    kd_env = _np.clip(1.0 - fss_ess - fms * ems[..., None], 0.0, 1.0) * (1.0 - metal[..., None])
    color += diff_albedo * kd_env * env_diff * 0.72 * ao[..., None]
    color += (fss_ess * env_spec + fms * ems[..., None] * env_diff) * spec_ao * horizon

    em_arr = tex_arrays.get('emissive')
    if em_arr is not None:
        color += _np.power(_np.clip(_samp(em_arr), 0.0, 1.0), 2.2) * 1.8

    # Subtle vignette for studio focus
    vign = _np.clip(1.0 - 0.07 * (vx0 * vx0 + vy0 * vy0) / (0.42 * 0.42), 0.88, 1.0)[..., None]
    color = _aces_filmic(color * vign)
    color = _linear_to_srgb_np(color)

    op_arr = tex_arrays.get('opacity')
    if op_arr is not None:
        alpha = _np.clip(_samp(op_arr)[..., 0], 0.0, 1.0)[..., None]
        if float(alpha.min()) < 0.99:
            cell = max(8, size // 16)
            yy, xx = _np.meshgrid(_np.arange(size) // cell, _np.arange(size) // cell, indexing='ij')
            chk = (((xx + yy) & 1) == 0)[..., None]
            bg = _np.where(chk, _np.float32(0.18), _np.float32(0.11))
            color = color * alpha + bg * (1.0 - alpha)

    rgb_u8 = (_np.clip(color, 0.0, 1.0) * 255.0).astype(_np.uint8)
    return QImage(rgb_u8.data, size, size, size * 3,
                  QImage.Format.Format_RGB888 if _PYSIDE6 else QImage.Format_RGB888).copy()


class SbsarPreviewClient(QObject):
    """Persistent background hython --preview-server client with request coalescing."""

    parms_loaded = Signal(str, list, list, str)       # (sbsar_path, specs, channels, err)
    preview_ready = Signal(str, dict, float, str)     # (sbsar_path, files_by_channel, elapsed_ms, err)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._closed = False
        self._pending_load = None
        self._pending_preview = None
        self._proc = None
        self._tmp_dir = tempfile.mkdtemp(prefix='sal_sbsar_prev_')
        self._req_seq = 0
        self._preview_rev = 0
        self._worker = None

    def _ensure_worker(self):
        if self._worker is None and not self._closed:
            self._worker = threading.Thread(target=self._run_loop, daemon=True, name='sal-sbsar-preview')
            self._worker.start()

    def request_load(self, sbsar_path: str):
        self._ensure_worker()
        with self._wake:
            self._pending_load = sbsar_path
            self._wake.notify_all()

    def request_preview(self, sbsar_path: str, parm_overrides: dict, channels: list[str] | None = None, res_px: int = _PREVIEW_RES_PX):
        self._ensure_worker()
        with self._wake:
            self._pending_preview = (
                sbsar_path,
                dict(parm_overrides or {}),
                list(channels or _PREVIEW_CHANNELS),
                int(res_px),
            )
            self._wake.notify_all()

    def _start_proc(self):
        from . import geo_preview
        hython = geo_preview._find_hython()
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'hython_sbsar_export.py')
        kwargs = {'env': geo_preview._subprocess_env()}
        if os.name == 'nt':
            kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        return subprocess.Popen(
            [hython, '-B', script, '--preview-server'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            **kwargs,
        )

    def _rpc(self, obj: dict) -> dict:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = self._start_proc()
        self._req_seq += 1
        obj = dict(obj)
        obj['id'] = self._req_seq
        self._proc.stdin.write(json.dumps(obj) + '\n')
        self._proc.stdin.flush()
        prefix = 'SAL_SBSAR_RESP:'
        for line in self._proc.stdout:
            if line.startswith(prefix):
                return json.loads(line[len(prefix):])
        raise RuntimeError('SBSAR preview process terminated unexpectedly.')

    def _run_loop(self):
        while True:
            load_path = None
            prev_job = None
            with self._wake:
                while not self._closed and self._pending_load is None and self._pending_preview is None:
                    self._wake.wait(timeout=0.5)
                if self._closed:
                    break
                if self._pending_load is not None:
                    load_path = self._pending_load
                    self._pending_load = None
                elif self._pending_preview is not None:
                    prev_job = self._pending_preview
                    self._pending_preview = None

            if load_path is not None:
                try:
                    resp = self._rpc({'cmd': 'load', 'sbsar_path': load_path})
                    if not self._closed:
                        if resp.get('ok'):
                            self.parms_loaded.emit(
                                load_path,
                                resp.get('parms', []),
                                resp.get('channels', []),
                                '',
                            )
                        else:
                            self.parms_loaded.emit(load_path, [], [], resp.get('error', 'Failed to load SBSAR.'))
                except Exception as exc:
                    self._kill_proc()
                    if not self._closed:
                        self.parms_loaded.emit(load_path, [], [], str(exc))

            if prev_job is not None:
                spath, overrides, channels, res_px = prev_job
                self._preview_rev += 1
                rev_dir = os.path.join(self._tmp_dir, f'rev_{self._preview_rev}')
                old_dir = os.path.join(self._tmp_dir, f'rev_{self._preview_rev - 2}')
                if self._preview_rev > 2 and os.path.isdir(old_dir):
                    shutil.rmtree(old_dir, ignore_errors=True)
                try:
                    resp = self._rpc({
                        'cmd': 'preview',
                        'sbsar_path': spath,
                        'out_dir': rev_dir,
                        'res_px': res_px,
                        'channels': channels,
                        'parm_overrides': overrides,
                    })
                    if not self._closed:
                        if resp.get('ok'):
                            self.preview_ready.emit(
                                spath,
                                resp.get('files', {}),
                                float(resp.get('elapsed_ms', 0.0)),
                                '',
                            )
                        else:
                            self.preview_ready.emit(spath, {}, 0.0, resp.get('error', 'Preview render failed.'))
                except Exception as exc:
                    self._kill_proc()
                    if not self._closed:
                        self.preview_ready.emit(spath, {}, 0.0, str(exc))

        self._kill_proc()

    def _kill_proc(self):
        p = self._proc
        self._proc = None
        if p is not None:
            try:
                if p.poll() is None:
                    p.stdin.write(json.dumps({'cmd': 'quit'}) + '\n')
                    p.stdin.flush()
                    p.wait(timeout=1.5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def shutdown(self):
        with self._wake:
            self._closed = True
            self._pending_load = None
            self._pending_preview = None
            self._wake.notify_all()
        self._kill_proc()
        if self._tmp_dir and os.path.isdir(self._tmp_dir):
            shutil.rmtree(self._tmp_dir, ignore_errors=True)


_PBR_VERT_SRC = """#version 330 core
in vec3 aPos;
in vec3 aNormal;
in vec3 aTangent;
in vec2 aUv;

uniform mat4 uMVP;
uniform mat4 uModel;
uniform sampler2D uHeight;
uniform int uIs3D;            // 0 = Plane, 1 = 3D Mesh, 2 = 3D HDRI Backdrop
uniform int uHasHeight;
uniform vec2 uViewScale;      // x = tiling, y = zoom
uniform vec4 uEnvParams;      // x = envYaw, y = envPitch, z = exposure, w = dispScale

out vec2 vUv;
out vec2 vQuad;
out vec3 vWorldPos;
out vec3 vWorldN;
out vec3 vWorldT;

void main() {
    if (uIs3D == 1) {
        vec3 pos = aPos;
        if (uHasHeight == 1 && uEnvParams.w > 0.0001) {
            vec2 huv = aUv * max(1.0, uViewScale.x);
            float h = textureLod(uHeight, huv, 0.0).r;
            pos += aNormal * ((h - 0.5) * uEnvParams.w);
        }
        vec4 wp = uModel * vec4(pos, 1.0);
        vWorldPos = wp.xyz;
        vWorldN = normalize(mat3(uModel) * aNormal);
        vWorldT = normalize(mat3(uModel) * aTangent);
        vUv = aUv;
        vQuad = aPos.xy;
        gl_Position = uMVP * vec4(pos, 1.0);
    } else {
        vQuad = aPos.xy;
        vUv = aUv;
        vWorldPos = aPos;
        vWorldN = vec3(0.0, 0.0, 1.0);
        vWorldT = vec3(1.0, 0.0, 0.0);
        gl_Position = vec4(aPos.xy, 0.0, 1.0);
    }
}
"""

_PBR_VERT_120_SRC = """#version 120
attribute vec3 aPos;
attribute vec3 aNormal;
attribute vec3 aTangent;
attribute vec2 aUv;

uniform mat4 uMVP;
uniform mat4 uModel;
uniform int uIs3D;

varying vec2 vUv;
varying vec2 vQuad;
varying vec3 vWorldPos;
varying vec3 vWorldN;
varying vec3 vWorldT;

void main() {
    if (uIs3D == 1) {
        vec4 wp = uModel * vec4(aPos, 1.0);
        vWorldPos = wp.xyz;
        vWorldN = normalize(mat3(uModel) * aNormal);
        vWorldT = normalize(mat3(uModel) * aTangent);
        vUv = aUv;
        vQuad = aPos.xy;
        gl_Position = uMVP * vec4(aPos, 1.0);
    } else {
        vQuad = aPos.xy;
        vUv = aUv;
        vWorldPos = aPos;
        vWorldN = vec3(0.0, 0.0, 1.0);
        vWorldT = vec3(1.0, 0.0, 0.0);
        gl_Position = vec4(aPos.xy, 0.0, 1.0);
    }
}
"""


def _frag_to_glsl120(src: str) -> str:
    """Adapt the GLSL 330 OpenPBR fragment shader to GLSL 120 for legacy/compat contexts."""
    s = src.replace('#version 330 core', '#version 120')
    s = s.replace(
        'in vec2 vUv;\nin vec2 vQuad;\nin vec3 vWorldPos;\nin vec3 vWorldN;\nin vec3 vWorldT;\nout vec4 fragColor;',
        'varying vec2 vUv;\nvarying vec2 vQuad;\nvarying vec3 vWorldPos;\nvarying vec3 vWorldN;\nvarying vec3 vWorldT;',
    )
    s = s.replace('texture(', 'texture2D(')
    s = s.replace('fragColor =', 'gl_FragColor =')
    return s

_PBR_FRAG_SRC = """#version 330 core
in vec2 vUv;
in vec2 vQuad;
in vec3 vWorldPos;
in vec3 vWorldN;
in vec3 vWorldT;
out vec4 fragColor;

uniform sampler2D uBaseColor;
uniform sampler2D uNormal;
uniform sampler2D uRoughness;
uniform sampler2D uMetallic;
uniform sampler2D uAO;
uniform sampler2D uHeight;
uniform sampler2D uEmissive;
uniform sampler2D uOpacity;
uniform sampler2D uSingleMap;

uniform int   uIs3D;          // 0 = Plane, 1 = 3D Mesh, 2 = 3D HDRI Backdrop
uniform int   uViewMode;      // 0 = OpenPBR Combined, 1 = Raw 2D Channel
uniform int   uEnvId;         // 0..5 predefined HDRI environments
uniform int   uHasNormal;
uniform int   uHasHeight;
uniform int   uHasAO;
uniform int   uHasEmissive;
uniform int   uHasOpacity;
uniform int   uFlipNormalY;   // 1 = DirectX normal map (-Y green -> +Y world up)
uniform vec2  uViewScale;     // x = tiling, y = zoom
uniform vec2  uPan;           // UV pan offset on Plane when zoomed
uniform vec4  uEnvParams;     // x = envYaw, y = envPitch, z = exposureEV, w = dispScale
uniform vec3  uCamPos;        // Camera world position in 3D mode

const float PI = 3.14159265359;

vec3 rotateEnvDir(vec3 d, vec2 envRot) {
    float ay = -envRot.x;
    float ax = envRot.y;
    float cy = cos(ay), sy = sin(ay);
    float cx = cos(ax), sx = sin(ax);
    vec3 r1 = vec3(d.x * cy + d.z * sy, d.y, -d.x * sy + d.z * cy);
    return vec3(r1.x, r1.y * cx - r1.z * sx, r1.y * sx + r1.z * cx);
}

vec3 unrotateEnvDir(vec3 d, vec2 envRot) {
    float ay = envRot.x;
    float ax = -envRot.y;
    float cy = cos(ay), sy = sin(ay);
    float cx = cos(ax), sx = sin(ax);
    vec3 r1 = vec3(d.x, d.y * cx - d.z * sx, d.y * sx + d.z * cx);
    return vec3(r1.x * cy + r1.z * sy, r1.y, -r1.x * sy + r1.z * cy);
}

vec3 evalHDRI(vec3 R, float rough, int envId, vec2 envRot) {
    vec3 d = normalize(rotateEnvDir(R, envRot));
    float r2 = rough * rough;
    float s = 0.05 + 0.72 * r2;
    float att = 1.0 / (1.0 + 3.0 * r2);
    float up_t = clamp(d.y * 0.5 + 0.5, 0.0, 1.0);
    float flr_t = clamp((-d.y - 0.08) / 0.45, 0.0, 1.0);
    float front = clamp((d.z + 0.20) / 0.55, 0.0, 1.0);

    if (envId == 1) {
        // 1: Studio Tomoco — Substance Designer classic high-contrast multi-strip studio
        float strip1 = exp(-pow((d.x - 0.48) / (0.11 + s * 0.65), 2.0)) * smoothstep(-0.35, 0.15, d.y) * smoothstep(0.95, 0.45, d.y);
        float strip2 = exp(-pow((d.x + 0.56) / (0.10 + s * 0.65), 2.0)) * smoothstep(-0.25, 0.20, d.y) * smoothstep(0.90, 0.40, d.y);
        float topBank = exp(-pow(d.x / (0.55 + s), 2.0) - pow((d.y - 0.82) / (0.18 + s * 0.6), 2.0));
        float backRim = exp(-pow((d.z + 0.85) / (0.28 + s), 2.0) - pow((d.y - 0.25) / (0.25 + s * 0.7), 2.0));
        vec3 base = vec3(0.025, 0.027, 0.032) + vec3(0.08, 0.085, 0.095) * up_t + vec3(0.035, 0.036, 0.04) * flr_t;
        return base
             + topBank * vec3(2.8, 2.8, 2.85) * att
             + strip1 * front * vec3(3.1, 3.0, 2.9) * att
             + strip2 * front * vec3(2.1, 2.25, 2.55) * att
             + backRim * vec3(1.5, 1.55, 1.7) * att;
    }

    if (envId == 2) {
        // 2: Warm Sunset — golden-hour low sun + amber horizon + twilight indigo zenith
        vec3 sunDir = normalize(vec3(0.68, 0.24, 0.68));
        float sunDot = max(0.0, dot(d, sunDir));
        float sunCore = pow(sunDot, mix(180.0, 6.0, rough)) * (4.5 * att);
        float sunGlow = pow(sunDot, mix(14.0, 2.5, rough)) * (0.95 / (1.0 + 1.2 * r2));
        float horiz = exp(-pow(d.y / (0.18 + s * 0.5), 2.0));
        vec3 zenith = vec3(0.07, 0.13, 0.28);
        vec3 horizonCol = vec3(0.92, 0.44, 0.22);
        vec3 ground = vec3(0.08, 0.06, 0.05);
        vec3 sky = mix(ground, mix(zenith, horizonCol, horiz), smoothstep(-0.18, 0.08, d.y));
        return sky + sunCore * vec3(1.35, 0.92, 0.55) + sunGlow * vec3(1.15, 0.62, 0.34);
    }

    if (envId == 3) {
        // 3: Overcast Sky — even cool-white northern dome for accurate albedo inspection
        float zenithBoost = smoothstep(-0.05, 0.85, d.y);
        float cloudBand = exp(-pow((d.y - 0.35) / (0.35 + s * 0.5), 2.0)) * 0.32;
        vec3 sky = mix(vec3(0.14, 0.15, 0.16), vec3(0.62, 0.68, 0.76), zenithBoost) + vec3(0.18, 0.20, 0.22) * cloudBand;
        return sky;
    }

    if (envId == 4) {
        // 4: Showroom — bright gallery ceiling strips + clean reflective floor
        float row1 = exp(-pow((d.x - 0.32) / (0.16 + s * 0.7), 2.0) - pow((d.y - 0.68) / (0.14 + s * 0.5), 2.0));
        float row2 = exp(-pow((d.x + 0.32) / (0.16 + s * 0.7), 2.0) - pow((d.y - 0.68) / (0.14 + s * 0.5), 2.0));
        float sideWin = exp(-pow((d.x + 0.85) / (0.22 + s), 2.0) - pow((d.y - 0.12) / (0.30 + s), 2.0));
        vec3 hall = vec3(0.09, 0.095, 0.105) + vec3(0.19, 0.20, 0.22) * up_t + vec3(0.14, 0.14, 0.15) * flr_t;
        return hall
             + (row1 + row2) * vec3(2.35, 2.38, 2.45) * att
             + sideWin * vec3(1.35, 1.48, 1.72) * att;
    }

    if (envId == 5) {
        // 5: Dark Rim — dramatic moody studio with warm-left & cool-right grazing rim strips
        float rimL = exp(-pow((d.x + 0.82) / (0.14 + s * 0.7), 2.0) - pow((d.y - 0.18) / (0.38 + s), 2.0));
        float rimR = exp(-pow((d.x - 0.82) / (0.14 + s * 0.7), 2.0) - pow((d.y - 0.22) / (0.38 + s), 2.0));
        float topAccent = exp(-pow(d.x / (0.35 + s), 2.0) - pow((d.y - 0.86) / (0.16 + s * 0.5), 2.0));
        vec3 dark = vec3(0.015, 0.017, 0.022) + vec3(0.045, 0.050, 0.062) * up_t;
        return dark
             + rimL * vec3(2.85, 1.85, 1.10) * att
             + rimR * vec3(1.10, 1.75, 2.95) * att
             + topAccent * vec3(1.15, 1.18, 1.25) * att;
    }

    // 0: Studio Softbox (Default) — balanced architectural softbox studio
    vec2 ov_p = vec2(d.x / (0.48 + s), (d.y - 0.52) / (0.24 + s * 0.8));
    float ov = exp(-dot(ov_p, ov_p)) * front * (1.85 * att);
    vec2 kp_p = vec2((d.x - 0.58) / (0.24 + s), (d.y - 0.16) / (0.34 + s));
    float kp = exp(-dot(kp_p, kp_p)) * front * (2.25 * att);
    vec2 cf_p = vec2((d.x + 0.62) / (0.26 + s), (d.y + 0.04) / (0.42 + s));
    float cf = exp(-dot(cf_p, cf_p)) * front * (1.50 * att);
    float rim_y = (d.y + 0.05) / (0.12 + s * 0.5);
    float rim = exp(-rim_y * rim_y) * (1.0 - front * 0.5) * (0.48 * att);
    vec3 dome = vec3(0.045, 0.048, 0.056)
              + vec3(0.145, 0.152, 0.175) * up_t
              + vec3(0.045, 0.042, 0.038) * flr_t;
    return dome
         + ov * vec3(1.04, 1.00, 0.95)
         + kp * vec3(1.12, 0.97, 0.82)
         + cf * vec3(0.72, 0.88, 1.18)
         + rim * vec3(0.90, 0.94, 1.06);
}

void envKeyLights(
    int envId, vec2 envRot,
    out vec3 L_key, out vec3 C_key,
    out vec3 L_fill, out vec3 C_fill,
    out vec3 L_rim, out vec3 C_rim
) {
    vec3 kDir, fDir, rDir;
    if (envId == 1) {
        // Studio Tomoco
        kDir = normalize(vec3(0.54, 0.58, 0.61));   C_key  = vec3(2.35, 2.34, 2.32);
        fDir = normalize(vec3(-0.68, 0.25, 0.68));  C_fill = vec3(0.75, 0.85, 1.05);
        rDir = normalize(vec3(-0.25, 0.52, -0.82)); C_rim  = vec3(1.10, 1.15, 1.28);
    } else if (envId == 2) {
        // Warm Sunset
        kDir = normalize(vec3(0.68, 0.26, 0.68));   C_key  = vec3(2.85, 1.75, 0.96);
        fDir = normalize(vec3(-0.55, 0.65, 0.52));  C_fill = vec3(0.38, 0.56, 1.02);
        rDir = normalize(vec3(-0.62, 0.34, -0.71)); C_rim  = vec3(0.85, 0.68, 0.92);
    } else if (envId == 3) {
        // Overcast Sky (neutral lookdev)
        kDir = normalize(vec3(0.25, 0.78, 0.58));   C_key  = vec3(1.25, 1.32, 1.42);
        fDir = normalize(vec3(-0.45, 0.55, 0.70));  C_fill = vec3(0.72, 0.78, 0.88);
        rDir = normalize(vec3(0.15, 0.60, -0.78));  C_rim  = vec3(0.65, 0.70, 0.80);
    } else if (envId == 4) {
        // Showroom
        kDir = normalize(vec3(0.42, 0.72, 0.55));   C_key  = vec3(2.15, 2.18, 2.24);
        fDir = normalize(vec3(-0.65, 0.35, 0.68));  C_fill = vec3(0.82, 0.90, 1.04);
        rDir = normalize(vec3(0.55, 0.48, -0.68));  C_rim  = vec3(1.05, 1.08, 1.18);
    } else if (envId == 5) {
        // Dark Rim
        kDir = normalize(vec3(-0.78, 0.30, 0.55));  C_key  = vec3(2.40, 1.60, 1.02);
        fDir = normalize(vec3(0.78, 0.35, 0.52));   C_fill = vec3(0.88, 1.38, 2.25);
        rDir = normalize(vec3(0.0, 0.76, -0.65));   C_rim  = vec3(1.15, 1.20, 1.32);
    } else {
        // Studio Softbox (Default)
        kDir = normalize(vec3(0.58, 0.45, 0.68));   C_key  = vec3(2.10, 2.00, 1.88);
        fDir = normalize(vec3(-0.62, 0.28, 0.72));  C_fill = vec3(0.62, 0.75, 1.00);
        rDir = normalize(vec3(-0.28, 0.55, -0.78)); C_rim  = vec3(0.92, 0.98, 1.12);
    }
    L_key = normalize(unrotateEnvDir(kDir, envRot));
    L_fill = normalize(unrotateEnvDir(fDir, envRot));
    L_rim = normalize(unrotateEnvDir(rDir, envRot));
}

vec3 evalIrradiance(vec3 N, vec3 T, vec3 B, int envId, vec2 envRot) {
    vec3 c0 = evalHDRI(N, 0.92, envId, envRot) * 0.40;
    vec3 c1 = evalHDRI(normalize(N + 0.65 * (T + B)), 0.92, envId, envRot) * 0.15;
    vec3 c2 = evalHDRI(normalize(N + 0.65 * (-T + B)), 0.92, envId, envRot) * 0.15;
    vec3 c3 = evalHDRI(normalize(N + 0.65 * (T - B)), 0.92, envId, envRot) * 0.15;
    vec3 c4 = evalHDRI(normalize(N - 0.65 * (T + B)), 0.92, envId, envRot) * 0.15;
    return c0 + c1 + c2 + c3 + c4;
}

vec3 evalSpecularIBL(vec3 N, vec3 V, vec3 R, float rough, int envId, vec2 envRot) {
    // Frostbite specular dominant direction pulls rough reflections toward N
    vec3 R_dom = normalize(mix(R, N, rough * rough * 0.42));
    vec3 center = evalHDRI(R_dom, rough, envId, envRot);
    if (rough <= 0.08) return center;
    vec3 upRef = (abs(R_dom.y) < 0.98) ? vec3(0.0, 1.0, 0.0) : vec3(1.0, 0.0, 0.0);
    vec3 rt = normalize(cross(upRef, R_dom));
    vec3 bt = normalize(cross(R_dom, rt));
    float spread = rough * 0.22;
    vec3 s1 = evalHDRI(normalize(R_dom + rt * spread + bt * spread * 0.5), rough, envId, envRot);
    vec3 s2 = evalHDRI(normalize(R_dom - rt * spread - bt * spread * 0.5), rough, envId, envRot);
    return center * 0.56 + (s1 + s2) * 0.22;
}

// OpenPBR 1.0: Energy-Preserving Oren-Nayar (EON) diffuse BRDF
vec3 openPBR_EON_Diffuse(vec3 albedo, float rough, float NoV, float NoL, float LoV) {
    float s = LoV - NoL * NoV;
    float t = (s > 0.0) ? max(NoL, NoV) : 1.0;
    float AF = 1.0 / (1.0 + (0.5 - 2.0 / (3.0 * PI)) * rough);
    float BF = rough * AF;
    vec3 f_ss = (albedo / PI) * (AF + BF * s / max(1e-4, t));
    float E_o = clamp(AF + BF * (0.5 * (1.0 - NoV)), 0.0, 1.0);
    float E_avg = AF + (2.0 / 3.0 - 28.0 / (15.0 * PI)) * BF;
    vec3 f_ms = (albedo * albedo * E_avg) / max(vec3(1e-4), PI * (vec3(1.0) - albedo * (1.0 - E_avg))) * (1.0 - E_o);
    return f_ss + f_ms * 0.45;
}

// OpenPBR 1.0: Conductor F82-Tint Fresnel (Kutz / Hoffman)
vec3 openPBR_ConductorF82(vec3 F0, vec3 F82, float cosTheta) {
    const float mu_bar = 1.0 / 7.0;
    const float denom = 0.05669964; // mu_bar * (1 - mu_bar)^6
    float u = clamp(1.0 - cosTheta, 0.0, 1.0);
    float u5 = u * u * u * u * u;
    vec3 F_sch = F0 + (vec3(1.0) - F0) * u5;
    vec3 F_sch_bar = F0 + (vec3(1.0) - F0) * 0.462664; // (1 - 1/7)^5
    vec3 b = (F_sch_bar * (vec3(1.0) - F82)) / denom;
    return clamp(F_sch - b * cosTheta * (u5 * u), 0.0, 1.0);
}

// OpenPBR 1.0: Height-Correlated Smith-GGX Visibility
float V_SmithGGXCorrelated(float NoV, float NoL, float a) {
    float a2 = a * a;
    float ggxV = NoL * sqrt(NoV * NoV * (1.0 - a2) + a2);
    float ggxL = NoV * sqrt(NoL * NoL * (1.0 - a2) + a2);
    return 0.5 / max(1e-4, ggxV + ggxL);
}

vec2 envBRDFApprox(float rough, float NoV) {
    const vec4 c0 = vec4(-1.0, -0.0275, -0.572, 0.022);
    const vec4 c1 = vec4(1.0, 0.0425, 1.04, -0.04);
    vec4 r = rough * c0 + c1;
    float a004 = min(r.x * r.x, exp2(-9.28 * NoV)) * r.x + r.y;
    return vec2(-1.04, 1.04) * a004 + r.zw;
}

vec3 evalOpenPBRDirect(
    vec3 N, vec3 V, vec3 L, vec3 lcol,
    vec3 albedo, float rough, float metallic, vec3 energyComp
) {
    float NoV = max(0.02, dot(N, V));
    float NoL = max(0.0, dot(N, L));
    if (NoL <= 0.0) return vec3(0.0);

    vec3 H = normalize(V + L);
    float NoH = max(0.0, dot(N, H));
    float VoH = max(0.0, dot(V, H));
    float LoV = dot(L, V);

    float a  = max(0.04, rough * rough);
    float a2 = a * a;
    float denom = NoH * NoH * (a2 - 1.0) + 1.0;
    float D = a2 / max(1e-5, PI * denom * denom);
    float Vis = V_SmithGGXCorrelated(NoV, NoL, a);

    // Dielectric F0 = 0.04 (IOR 1.5), Conductor uses OpenPBR F82-Tint Fresnel
    float u = 1.0 - VoH;
    float u5 = u * u * u * u * u;
    vec3 F_diel = vec3(0.04) + vec3(0.96) * u5;
    vec3 F82 = mix(vec3(0.84), albedo, 0.35);
    vec3 F_cond = openPBR_ConductorF82(albedo, F82, VoH);
    vec3 F = mix(F_diel, F_cond, metallic);

    vec3 spec = (D * Vis) * F * energyComp;
    vec3 kd = (vec3(1.0) - F_diel) * (1.0 - metallic);
    vec3 diff = kd * openPBR_EON_Diffuse(albedo, rough, NoV, NoL, LoV);
    return (diff + spec) * NoL * lcol;
}

// AgX 6th-order contrast approximation + Punchy Lookdev Transform
vec3 agxDefaultContrastApprox(vec3 x) {
    vec3 x2 = x * x;
    vec3 x4 = x2 * x2;
    return + 15.5     * x4 * x2
           - 40.14    * x4 * x
           + 31.96    * x4
           - 6.868    * x2 * x
           + 0.4298   * x2
           + 0.1191   * x
           - 0.00232;
}

vec3 agxTonemap(vec3 val) {
    mat3 agx_mat = mat3(
        0.842479062253094,  0.0423282422610123, 0.0423756549057051,
        0.0784335999999992, 0.878468636469772,  0.0784336,
        0.0792237451477643, 0.0791661274605434, 0.879142973793104
    );
    mat3 agx_mat_inv = mat3(
         1.19687900512017,  -0.0528968517574562, -0.0529716355144438,
        -0.0980208811401368, 1.15190312990417,   -0.0980434501171241,
        -0.0990297440797205, -0.0989611768448433, 1.15107367264116
    );
    val = max(vec3(0.0), val);
    val = agx_mat * val;
    val = clamp(log2(max(val, vec3(1e-6))), -12.47393, 4.026069);
    val = (val + 12.47393) / (4.026069 + 12.47393);
    val = agxDefaultContrastApprox(val);
    val = clamp(agx_mat_inv * val, 0.0, 1.0);
    // Convert AgX sRGB-domain curve back to linear with Punchy lookdev polish
    val = pow(val, vec3(2.2));
    float luma = dot(val, vec3(0.2126, 0.7152, 0.0722));
    val = max(vec3(0.0), mix(vec3(luma), val, 1.12));
    return clamp(pow(val, vec3(1.05)), 0.0, 1.0);
}

vec3 sRGBToLinear(vec3 c) {
    vec3 lo = c / 12.92;
    vec3 hi = pow((max(c, vec3(0.04045)) + 0.055) / 1.055, vec3(2.4));
    return mix(lo, hi, step(vec3(0.04045), c));
}

vec3 linearToSRGB(vec3 x) {
    vec3 lo = x * 12.92;
    vec3 hi = 1.055 * pow(max(x, vec3(0.0)), vec3(1.0 / 2.4)) - 0.055;
    return mix(lo, hi, step(vec3(0.0031308), x));
}

void main() {
    float expMult = exp2(clamp(uEnvParams.z, -3.0, 3.0));
    vec2 envRot = uEnvParams.xy;

    // 3D Studio blurred HDRI backdrop pass
    if (uIs3D == 2) {
        vec3 fwd = normalize(-uCamPos);
        vec3 right = normalize(cross(fwd, vec3(0.0, 1.0, 0.0)));
        vec3 up = normalize(cross(right, fwd));
        vec3 bgDir = normalize(fwd * 1.75 + right * vQuad.x + up * vQuad.y);
        vec3 bg = evalHDRI(bgDir, 0.68, uEnvId, envRot) * (0.34 * expMult);
        float vign = clamp(1.0 - 0.22 * dot(vQuad, vQuad), 0.55, 1.0);
        bg = linearToSRGB(agxTonemap(bg * vign));
        float dither = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453) - 0.5;
        fragColor = vec4(clamp(bg + dither / 255.0, 0.0, 1.0), 1.0);
        return;
    }

    float tiling = max(1.0, uViewScale.x);
    float zoom = max(1.0, uViewScale.y);
    vec2 centeredUv = (uIs3D == 1) ? vUv : ((vUv - 0.5) / zoom + 0.5 + uPan);
    vec2 uv = centeredUv * tiling;

    if (uViewMode == 1) {
        fragColor = vec4(texture(uSingleMap, uv).rgb, 1.0);
        return;
    }

    vec3 V, N_geo, T, B;
    if (uIs3D == 1) {
        N_geo = normalize(vWorldN);
        T = normalize(vWorldT - N_geo * dot(vWorldT, N_geo));
        B = normalize(cross(N_geo, T));
        V = normalize(uCamPos - vWorldPos);
    } else {
        N_geo = vec3(0.0, 0.0, 1.0);
        T = vec3(1.0, 0.0, 0.0);
        B = vec3(0.0, 1.0, 0.0);
        V = normalize(vec3(-vQuad.x * 0.42, -vQuad.y * 0.42, 1.65));
    }

    // Steep Parallax Occlusion Mapping on Plane (3D meshes use real vertex displacement)
    float hSample = 0.5;
    if (uHasHeight == 1) {
        if (uIs3D == 0) {
            const float steps = 16.0;
            float layerDepth = 1.0 / steps;
            float depthScale = 0.022 * tiling / zoom;
            vec2 deltaUv = vec2(-V.x, V.y) / max(0.35, V.z) * depthScale / steps;
            vec2 curUv = uv;
            float curLayer = 0.0;
            float curMap = 1.0 - texture(uHeight, curUv).r;
            for (int i = 0; i < 16; ++i) {
                if (curLayer >= curMap) break;
                curUv += deltaUv;
                curMap = 1.0 - texture(uHeight, curUv).r;
                curLayer += layerDepth;
            }
            vec2 stepUv = deltaUv * 0.5;
            float stepLayer = layerDepth * 0.5;
            for (int j = 0; j < 5; ++j) {
                if (curLayer > curMap) {
                    curUv -= stepUv;
                    curLayer -= stepLayer;
                } else {
                    curUv += stepUv;
                    curLayer += stepLayer;
                }
                curMap = 1.0 - texture(uHeight, curUv).r;
                stepUv *= 0.5;
                stepLayer *= 0.5;
            }
            uv = curUv;
            hSample = 1.0 - curMap;
        } else {
            hSample = texture(uHeight, uv).r;
        }
    }

    vec3 albedo = sRGBToLinear(clamp(texture(uBaseColor, uv).rgb, 0.0, 1.0));
    float rough = clamp(texture(uRoughness, uv).r, 0.04, 1.0);
    float metallic = clamp(texture(uMetallic, uv).r, 0.0, 1.0);

    vec3 N = N_geo;
    if (uHasNormal == 1) {
        vec3 n_ts = texture(uNormal, uv).rgb * 2.0 - 1.0;
        if (uFlipNormalY == 1) n_ts.y = -n_ts.y;
        n_ts.z = max(0.05, n_ts.z);
        n_ts = normalize(n_ts);
        N = normalize(T * n_ts.x + B * n_ts.y + N_geo * n_ts.z);
    } else if (uHasHeight == 1) {
        float eps = 1.0 / 1024.0;
        float hL = texture(uHeight, uv - vec2(eps, 0.0)).r;
        float hR = texture(uHeight, uv + vec2(eps, 0.0)).r;
        float hD = texture(uHeight, uv + vec2(0.0, eps)).r;
        float hU = texture(uHeight, uv - vec2(0.0, eps)).r;
        vec3 n_ts = normalize(vec3((hL - hR) * 5.0, (hD - hU) * 5.0, 1.0));
        N = normalize(T * n_ts.x + B * n_ts.y + N_geo * n_ts.z);
    }

    // Kaplanyan-Hill geometric specular anti-aliasing
    vec3 dndu = dFdx(N);
    vec3 dndv = dFdy(N);
    float nVar = max(dot(dndu, dndu), dot(dndv, dndv));
    float roughAA = sqrt(clamp(rough * rough + min(2.0 * nVar, 0.18), 0.0016, 1.0));

    float ao = 1.0;
    if (uHasAO == 1) {
        ao = clamp(texture(uAO, uv).r, 0.0, 1.0);
    } else if (uHasHeight == 1) {
        ao = clamp(0.68 + 0.38 * hSample, 0.42, 1.0);
    }

    vec3 L_key, C_key, L_fill, C_fill, L_rim, C_rim;
    envKeyLights(uEnvId, envRot, L_key, C_key, L_fill, C_fill, L_rim, C_rim);

    // Soft height self-shadowing along L_key on Plane
    float heightShadow = 1.0;
    if (uHasHeight == 1 && uIs3D == 0) {
        vec2 shDir = vec2(L_key.x, -L_key.y) / max(0.40, L_key.z) * (0.022 * tiling / zoom);
        float maxBlock = 0.0;
        for (int s = 1; s <= 5; ++s) {
            float t = float(s) / 5.0;
            float shH = texture(uHeight, uv + shDir * t).r;
            float block = (shH - hSample - t * 0.22) * (1.0 - t * 0.55);
            maxBlock = max(maxBlock, block);
        }
        heightShadow = clamp(1.0 - maxBlock * 2.2, 0.38, 1.0);
    }

    // OpenPBR Multi-Scattering GGX energy compensation
    float ndotv = max(0.02, dot(N, V));
    vec3 F0 = mix(vec3(0.04), albedo, metallic);
    vec2 dfg = envBRDFApprox(roughAA, ndotv);
    vec3 FssEss = F0 * dfg.x + vec3(dfg.y);
    float Ess = max(0.05, dfg.x + dfg.y);
    float Ems = clamp(1.0 - Ess, 0.0, 1.0);
    vec3 Favg = F0 + (1.0 - F0) / 21.0;
    vec3 Fms = FssEss * Favg / max(vec3(1e-4), 1.0 - Ems * Favg);
    vec3 energyComp = 1.0 + F0 * (1.0 / Ess - 1.0);

    vec3 direct = evalOpenPBRDirect(N, V, L_key, C_key, albedo, roughAA, metallic, energyComp) * heightShadow;
    direct += evalOpenPBRDirect(N, V, L_fill, C_fill, albedo, roughAA, metallic, energyComp);
    if (uIs3D == 1) {
        direct += evalOpenPBRDirect(N, V, L_rim, C_rim, albedo, roughAA, metallic, energyComp);
    }
    vec3 color = direct * (0.28 + 0.72 * ao);

    // Rotatable Multi-Tap HDRI IBL + Lagarde Specular Occlusion + Horizon Fade
    vec3 R = reflect(-V, N);
    vec3 envSpec = evalSpecularIBL(N, V, R, roughAA, uEnvId, envRot);
    vec3 envDiff = evalIrradiance(N, T, B, uEnvId, envRot);

    float specAO = clamp(pow(max(1e-4, ndotv + ao), exp2(-16.0 * roughAA - 1.0)) - 1.0 + ao, 0.0, 1.0);
    float horizon = clamp(1.0 + dot(R, N_geo), 0.0, 1.0);
    horizon *= horizon;
    vec3 kd_env = clamp(vec3(1.0) - FssEss - Fms * Ems, 0.0, 1.0) * (1.0 - metallic);

    color += albedo * kd_env * envDiff * 0.74 * ao;
    color += (FssEss * envSpec + Fms * Ems * envDiff) * specAO * horizon;

    if (uHasEmissive == 1) {
        color += sRGBToLinear(clamp(texture(uEmissive, uv).rgb, 0.0, 1.0)) * 2.0;
    }

    float vign = (uIs3D == 1) ? 1.0 : clamp(1.0 - 0.05 * dot(vQuad, vQuad), 0.90, 1.0);
    color = linearToSRGB(agxTonemap(color * expMult * vign));

    float dither = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453) - 0.5;
    color = clamp(color + dither / 255.0, 0.0, 1.0);

    if (uHasOpacity == 1) {
        float alpha = clamp(texture(uOpacity, uv).r, 0.0, 1.0);
        if (alpha < 0.99) {
            if (uIs3D == 1) {
                if (alpha < 0.35) discard;
            } else {
                vec2 cell = floor(centeredUv * 16.0);
                float chk = mod(cell.x + cell.y, 2.0);
                vec3 bg = mix(vec3(0.11), vec3(0.18), step(0.5, chk));
                color = mix(bg, color, alpha);
            }
        }
    }

    fragColor = vec4(color, 1.0);
}
"""


if _HAS_OPENGL:
    class _GlMaterialViewport(QOpenGLWidget):
        """Hardware OpenGL PBR fragment-shader viewport for instant 120 FPS lighting."""

        gl_failed = Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            try:
                fmt = QSurfaceFormat(self.format())
                fmt.setSamples(4)
                fmt.setDepthBufferSize(24)
                self.setFormat(fmt)
            except Exception:
                pass
            self._prog = None
            self._vao = None
            self._meshes: dict = {}
            self._gl_ok = False
            self._emitted_failure = False
            self._verify_next_paint = False
            self._expected_bc_p75 = 0
            self._u_locs: dict[str, int] = {}
            self._textures: dict[str, 'QOpenGLTexture'] = {}
            self._default_texs: dict[str, 'QOpenGLTexture'] = {}
            self._pending_paths: dict[str, str] | None = None
            self._tex_paths: dict[str, str] = {}
            self._mode = 'combined'
            self._surface = 'plane'
            self._env_id = 0
            self._exposure = 0.0
            self._disp_scale = 0.04
            self._tiling = 1.0
            self._zoom = 1.0
            self._pan_x = 0.0
            self._pan_y = 0.0
            self._flip_normal_y = False
            self._light_x = 0.26
            self._light_y = 0.24
            self._cam_yaw = 0.52
            self._cam_pitch = 0.32
            self._cam_dist = 2.65
            self._cam_target_x = 0.0
            self._cam_target_y = 0.0
            self._cam_target_z = 0.0

        def is_gl_ready(self) -> bool:
            return self._gl_ok

        def _fail_gl(self, reason: str):
            self._gl_ok = False
            if not self._emitted_failure:
                self._emitted_failure = True
                self.gl_failed.emit(reason)

        def set_state(
            self,
            mode: str,
            tiling: float,
            zoom: float,
            lx: float,
            ly: float,
            pan_x: float = 0.0,
            pan_y: float = 0.0,
            flip_normal_y: bool = False,
            surface: str = 'plane',
            env_id: int = 0,
            exposure: float = 0.0,
            disp_scale: float = 0.04,
            cam_yaw: float = 0.52,
            cam_pitch: float = 0.32,
            cam_dist: float = 2.65,
            cam_target: tuple[float, float, float] = (0.0, 0.0, 0.0),
        ):
            self._mode = mode
            self._tiling = tiling
            self._zoom = zoom
            self._pan_x = pan_x
            self._pan_y = pan_y
            self._flip_normal_y = bool(flip_normal_y)
            self._light_x = lx
            self._light_y = ly
            self._surface = surface or 'plane'
            self._env_id = int(env_id)
            self._exposure = float(exposure)
            self._disp_scale = float(disp_scale)
            self._cam_yaw = float(cam_yaw)
            self._cam_pitch = float(cam_pitch)
            self._cam_dist = float(cam_dist)
            tx, ty, tz = cam_target if cam_target is not None else (0.0, 0.0, 0.0)
            self._cam_target_x = float(tx)
            self._cam_target_y = float(ty)
            self._cam_target_z = float(tz)
            self.update()

        def set_texture_paths(self, paths: dict[str, str]):
            self._tex_paths = dict(paths or {})
            self._pending_paths = dict(paths or {})
            self.update()

        def _make_solid_tex(self, r: int, g: int, b: int):
            img = QImage(2, 2, QImage.Format.Format_RGBA8888)
            img.fill(QColor(r, g, b))
            tex = QOpenGLTexture(img, QOpenGLTexture.MipMapGeneration.DontGenerateMipMaps)
            tex.setWrapMode(QOpenGLTexture.WrapMode.Repeat)
            tex.setMinMagFilters(QOpenGLTexture.Filter.Nearest, QOpenGLTexture.Filter.Nearest)
            return tex

        def _upload_pending_textures(self):
            if self._pending_paths is None:
                return
            paths = self._pending_paths
            self._pending_paths = None
            for t in self._textures.values():
                try:
                    t.destroy()
                except Exception:
                    pass
            self._textures.clear()
            self._expected_bc_p75 = 0

            gl = self.context().functions()
            gl.glActiveTexture(0x84C0)  # GL_TEXTURE0
            gl.glPixelStorei(0x0CF5, 4)  # GL_UNPACK_ALIGNMENT
            for pname in (0x0CF2, 0x0CF3, 0x0CF4):  # ROW_LENGTH / SKIP_ROWS / SKIP_PIXELS
                try:
                    gl.glPixelStorei(pname, 0)
                except Exception:
                    pass

            rgba_fmt = QImage.Format.Format_RGBA8888
            attempted = 0
            for ch, path in paths.items():
                if not path or not os.path.isfile(path):
                    continue
                attempted += 1
                img = QImage(path)
                if img.isNull():
                    continue
                if img.format() != rgba_fmt:
                    img = img.convertToFormat(rgba_fmt)
                if img.isNull():
                    continue
                if ch == 'basecolor':
                    vals = []
                    w, h = img.width(), img.height()
                    for sy in range(4):
                        py = min(h - 1, int((sy + 0.5) * h / 4.0))
                        for sx in range(4):
                            px = min(w - 1, int((sx + 0.5) * w / 4.0))
                            c = img.pixelColor(px, py)
                            vals.append(max(c.red(), c.green(), c.blue()))
                    vals.sort()
                    self._expected_bc_p75 = vals[int(len(vals) * 0.75)] if vals else 0
                tex = QOpenGLTexture(img, QOpenGLTexture.MipMapGeneration.GenerateMipMaps)
                if not tex.isCreated() or tex.textureId() == 0:
                    continue
                tex.setWrapMode(QOpenGLTexture.WrapMode.Repeat)
                tex.setMinMagFilters(
                    QOpenGLTexture.Filter.LinearMipMapLinear,
                    QOpenGLTexture.Filter.Linear,
                )
                try:
                    tex.setMaximumAnisotropy(8.0)
                except Exception:
                    pass
                self._textures[ch] = tex
            if attempted > 0 and not self._textures:
                self._fail_gl('Failed to upload SBSAR textures to OpenGL.')
            elif self._textures:
                self._verify_next_paint = True

        def _verify_rendered_output(self):
            if self._emitted_failure or not self._gl_ok or not self.isVisible() or self._mode != 'combined':
                return
            if 'basecolor' not in self._textures or self._expected_bc_p75 < 45:
                return
            try:
                fb = self.grabFramebuffer()
                if fb.isNull():
                    return
                w, h = fb.width(), fb.height()
                if self._surface == 'plane':
                    side = max(16, min(w, h) - 16)
                    x0 = (w - side) // 2
                    y0 = (h - side) // 2
                else:
                    side = max(16, int(min(w, h) * 0.45))
                    x0 = (w - side) // 2
                    y0 = (h - side) // 2
                vals = []
                for gy in range(5):
                    py = min(h - 1, max(0, int(y0 + (gy + 0.5) * side / 5.0)))
                    for gx in range(5):
                        px = min(w - 1, max(0, int(x0 + (gx + 0.5) * side / 5.0)))
                        c = fb.pixelColor(px, py)
                        vals.append(max(c.red(), c.green(), c.blue()))
                vals.sort()
                median_val = vals[len(vals) // 2] if vals else 0
                if median_val <= 24:
                    self._fail_gl('OpenGL shader sampled empty textures; switching to CPU PBR renderer.')
            except Exception:
                pass

        def _ensure_mesh(self, shape: str):
            key = str(shape or 'plane').strip().lower()
            hit = self._meshes.get(key)
            if hit is not None:
                return hit
            vb_bytes, ib_bytes, idx_count = _build_preview_mesh(key)
            vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
            ebo = QOpenGLBuffer(QOpenGLBuffer.Type.IndexBuffer)
            if not vbo.create() or not ebo.create():
                return None
            vbo.bind()
            vbo.allocate(vb_bytes, len(vb_bytes))
            vbo.release()
            ebo.bind()
            ebo.allocate(ib_bytes, len(ib_bytes))
            ebo.release()
            entry = (vbo, ebo, idx_count)
            self._meshes[key] = entry
            return entry

        def _draw_mesh(self, gl, shape: str):
            entry = self._ensure_mesh(shape)
            if entry is None:
                return
            vbo, ebo, idx_count = entry
            vbo.bind()
            ebo.bind()
            stride = 44  # pos(3) + normal(3) + tangent(3) + uv(2) = 11 float32s
            self._prog.enableAttributeArray(0)
            self._prog.setAttributeBuffer(0, 0x1406, 0, 3, stride)
            self._prog.enableAttributeArray(1)
            self._prog.setAttributeBuffer(1, 0x1406, 12, 3, stride)
            self._prog.enableAttributeArray(2)
            self._prog.setAttributeBuffer(2, 0x1406, 24, 3, stride)
            self._prog.enableAttributeArray(3)
            self._prog.setAttributeBuffer(3, 0x1406, 36, 2, stride)
            gl.glDrawElements(0x0004, idx_count, 0x1405, _EBO_ZERO)
            for idx in (3, 2, 1, 0):
                self._prog.disableAttributeArray(idx)
            ebo.release()
            vbo.release()

        def _compile_shader_pair(self, vert_src: str, frag_src: str):
            prog = QOpenGLShaderProgram(self)
            ok_v = prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vert_src)
            ok_f = prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, frag_src)
            if ok_v and ok_f:
                prog.bindAttributeLocation('aPos', 0)
                prog.bindAttributeLocation('aNormal', 1)
                prog.bindAttributeLocation('aTangent', 2)
                prog.bindAttributeLocation('aUv', 3)
            ok_l = prog.link() if (ok_v and ok_f) else False
            if ok_v and ok_f and ok_l:
                return prog, ''
            return None, (prog.log() or 'Shader compilation/link failed')

        def initializeGL(self):
            try:
                self._vao = QOpenGLVertexArrayObject(self)
                self._vao.create()
                if self._vao.isCreated():
                    self._vao.bind()
                if self._ensure_mesh('plane') is None:
                    self._fail_gl('Could not create OpenGL vertex buffer.')
                    return
                if self._vao.isCreated():
                    self._vao.release()

                prog, err = self._compile_shader_pair(_PBR_VERT_SRC, _PBR_FRAG_SRC)
                if prog is None:
                    prog, err = self._compile_shader_pair(_PBR_VERT_120_SRC, _frag_to_glsl120(_PBR_FRAG_SRC))
                if prog is None:
                    self._fail_gl(err)
                    return
                self._prog = prog

                self._default_texs = {
                    'white': self._make_solid_tex(255, 255, 255),
                    'black': self._make_solid_tex(0, 0, 0),
                    'mid': self._make_solid_tex(115, 115, 115),
                    'normal': self._make_solid_tex(128, 128, 255),
                    'gray': self._make_solid_tex(90, 90, 90),
                }
                for uname in (
                    'uBaseColor', 'uNormal', 'uRoughness', 'uMetallic', 'uAO',
                    'uHeight', 'uEmissive', 'uOpacity', 'uSingleMap',
                    'uMVP', 'uModel', 'uCamPos',
                    'uIs3D', 'uViewMode', 'uEnvId',
                    'uHasNormal', 'uHasHeight', 'uHasAO',
                    'uHasEmissive', 'uHasOpacity', 'uFlipNormalY',
                    'uViewScale', 'uPan', 'uEnvParams',
                ):
                    self._u_locs[uname] = self._prog.uniformLocation(uname)
                self._gl_ok = True
            except Exception as exc:
                self._fail_gl(str(exc))

        def paintGL(self):
            if not self._gl_ok or self._prog is None:
                self._fail_gl('OpenGL shader unavailable.')
                return
            gl = self.context().functions()
            dpr = max(1.0, float(self.devicePixelRatioF()))
            pw = max(1, int(round(self.width() * dpr)))
            ph = max(1, int(round(self.height() * dpr)))
            gl.glDisable(0x0B71)  # GL_DEPTH_TEST
            gl.glDisable(0x0B44)  # GL_CULL_FACE
            gl.glDisable(0x0C11)  # GL_SCISSOR_TEST
            gl.glDisable(0x0BE2)  # GL_BLEND
            gl.glDisable(0x0B90)  # GL_STENCIL_TEST
            gl.glViewport(0, 0, pw, ph)
            gl.glClearColor(0.082, 0.090, 0.102, 1.0)
            gl.glClear(0x00004100)  # GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT

            self._upload_pending_textures()
            if not self._textures:
                return

            if self._vao is not None and self._vao.isCreated():
                self._vao.bind()
            self._prog.bind()

            tex_bc = self._textures.get('basecolor') or self._default_texs['gray']
            tex_n = self._textures.get('normal') or self._default_texs['normal']
            tex_r = self._textures.get('roughness') or self._default_texs['mid']
            tex_m = self._textures.get('metalness') or self._default_texs['black']
            tex_ao = self._textures.get('ao') or self._default_texs['white']
            tex_h = self._textures.get('displacement') or self._default_texs['mid']
            tex_em = self._textures.get('emissive') or self._default_texs['black']
            tex_op = self._textures.get('opacity') or self._default_texs['white']
            single = self._textures.get(self._mode) or self._textures.get('basecolor') or next(iter(self._textures.values()))

            bindings = (
                ('uBaseColor', 0, tex_bc),
                ('uNormal', 1, tex_n),
                ('uRoughness', 2, tex_r),
                ('uMetallic', 3, tex_m),
                ('uAO', 4, tex_ao),
                ('uHeight', 5, tex_h),
                ('uEmissive', 6, tex_em),
                ('uOpacity', 7, tex_op),
                ('uSingleMap', 8, single),
            )
            locs = self._u_locs
            for u_name, unit, tex_obj in bindings:
                tex_obj.bind(unit)
                loc = locs.get(u_name, -1)
                if loc >= 0:
                    self._prog.setUniformValue(loc, int(unit))

            def _set_i(name, val):
                loc = locs.get(name, -1)
                if loc >= 0:
                    self._prog.setUniformValue(loc, int(val))

            _set_i('uViewMode', 0 if self._mode == 'combined' else 1)
            _set_i('uEnvId', self._env_id)
            _set_i('uHasNormal', 1 if 'normal' in self._textures else 0)
            _set_i('uHasHeight', 1 if 'displacement' in self._textures else 0)
            _set_i('uHasAO', 1 if 'ao' in self._textures else 0)
            _set_i('uHasEmissive', 1 if 'emissive' in self._textures else 0)
            _set_i('uHasOpacity', 1 if 'opacity' in self._textures else 0)
            _set_i('uFlipNormalY', 1 if self._flip_normal_y else 0)
            vs_loc = locs.get('uViewScale', -1)
            if vs_loc >= 0:
                self._prog.setUniformValue(vs_loc, float(self._tiling), float(self._zoom))
            pan_loc = locs.get('uPan', -1)
            if pan_loc >= 0:
                self._prog.setUniformValue(pan_loc, float(self._pan_x), float(self._pan_y))

            is_3d = (self._mode == 'combined' and self._surface != 'plane')
            ep_loc = locs.get('uEnvParams', -1)
            if not is_3d:
                pad = int(round(6.0 * dpr))
                side = max(16, min(pw, ph) - pad * 2)
                gl.glViewport((pw - side) // 2, (ph - side) // 2, side, side)
                ident = QMatrix4x4()
                for mname in ('uMVP', 'uModel'):
                    mloc = locs.get(mname, -1)
                    if mloc >= 0:
                        self._prog.setUniformValue(mloc, ident)
                cloc = locs.get('uCamPos', -1)
                if cloc >= 0:
                    self._prog.setUniformValue(cloc, 0.0, 0.0, 2.5)
                if ep_loc >= 0:
                    self._prog.setUniformValue(ep_loc, float(self._light_x), float(self._light_y), float(self._exposure), 0.0)
                _set_i('uIs3D', 0)
                self._draw_mesh(gl, 'plane')
            else:
                gl.glViewport(0, 0, pw, ph)
                cy, sy = math.cos(self._cam_yaw), math.sin(self._cam_yaw)
                cp, sp = math.cos(self._cam_pitch), math.sin(self._cam_pitch)
                dist = max(1.5, min(4.8, self._cam_dist))
                cam_offset = QVector3D(dist * cp * sy, dist * sp, dist * cp * cy)
                target = QVector3D(self._cam_target_x, self._cam_target_y, self._cam_target_z)
                cam = target + cam_offset

                proj = QMatrix4x4()
                proj.perspective(38.0, pw / max(1.0, float(ph)), 0.1, 20.0)
                view = QMatrix4x4()
                view.lookAt(cam, target, QVector3D(0.0, 1.0, 0.0))
                model = QMatrix4x4()
                mvp = proj * view * model

                cloc = locs.get('uCamPos', -1)
                if cloc >= 0:
                    self._prog.setUniformValue(
                        cloc, float(cam_offset.x()), float(cam_offset.y()), float(cam_offset.z()),
                    )
                if ep_loc >= 0:
                    self._prog.setUniformValue(
                        ep_loc, float(self._light_x), float(self._light_y),
                        float(self._exposure), float(self._disp_scale),
                    )

                # Pass 1: Blurred studio HDRI backdrop
                gl.glDisable(0x0B71)  # GL_DEPTH_TEST
                gl.glDisable(0x0B44)  # GL_CULL_FACE
                gl.glDepthMask(False)
                _set_i('uIs3D', 2)
                self._draw_mesh(gl, 'plane')
                gl.glDepthMask(True)

                # Pass 2: 3D preview mesh
                gl.glEnable(0x0B71)   # GL_DEPTH_TEST
                gl.glEnable(0x0B44)   # GL_CULL_FACE
                gl.glEnable(0x809D)   # GL_MULTISAMPLE
                if cloc >= 0:
                    self._prog.setUniformValue(cloc, float(cam.x()), float(cam.y()), float(cam.z()))
                mvp_loc = locs.get('uMVP', -1)
                if mvp_loc >= 0:
                    self._prog.setUniformValue(mvp_loc, mvp)
                mod_loc = locs.get('uModel', -1)
                if mod_loc >= 0:
                    self._prog.setUniformValue(mod_loc, model)
                _set_i('uIs3D', 1)
                self._draw_mesh(gl, self._surface)

            for _u_name, unit, tex_obj in bindings:
                tex_obj.release(unit)
            gl.glActiveTexture(0x84C0)  # GL_TEXTURE0
            self._prog.release()
            if self._vao is not None and self._vao.isCreated():
                self._vao.release()

            if self._verify_next_paint:
                self._verify_next_paint = False
                gl_err = gl.glGetError()
                if gl_err != 0:
                    QTimer.singleShot(0, lambda e=gl_err: self._fail_gl(f'OpenGL draw error {e}'))
                else:
                    QTimer.singleShot(0, self._verify_rendered_output)

        def destroy_gl(self):
            if not self._gl_ok and not self._meshes and self._vao is None:
                return
            try:
                self.makeCurrent()
                for t in self._textures.values():
                    t.destroy()
                for t in self._default_texs.values():
                    t.destroy()
                self._textures.clear()
                self._default_texs.clear()
                for vbo, ebo, _cnt in self._meshes.values():
                    vbo.destroy()
                    ebo.destroy()
                self._meshes.clear()
                if self._vao is not None:
                    self._vao.destroy()
                self.doneCurrent()
            except Exception:
                pass
            self._gl_ok = False
else:
    _GlMaterialViewport = None


class SbsarPreviewCanvas(QWidget):
    """Interactive PBR Combined (GLSL shader with CPU fallback) / 2D Channel canvas."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 320)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding if _PYSIDE6 else QSizePolicy.Expanding,
            QSizePolicy.Policy.Expanding if _PYSIDE6 else QSizePolicy.Expanding,
        )
        self._mode = 'combined'  # 'combined' or channel key ('basecolor', 'normal', ...)
        self._surface = 'plane'
        self._env_id = 0
        self._exposure = 0.0
        self._disp_scale = 0.04
        self._tiling = 1.0
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._flip_normal_y = False
        self._light_yaw = 0.28
        self._light_pitch = 0.28
        self._cam_yaw = 0.52
        self._cam_pitch = 0.32
        self._cam_dist = 2.65
        self._cam_target = [0.0, 0.0, 0.0]
        self._drag_pos = None
        self._env_drag_pos = None
        self._pan_pos = None
        self._pan_is_3d = False
        self._cpu_drag_timer = QTimer(self)
        self._cpu_drag_timer.setSingleShot(True)
        self._cpu_drag_timer.setInterval(20)
        self._cpu_drag_timer.timeout.connect(self._on_cpu_drag_tick)
        self._tex_paths: dict[str, str] = {}
        self._tex_arrays: dict = {}
        self._channel_pixmaps: dict[str, QPixmap] = {}
        self._combined_image: QImage = QImage()
        self._placeholder_text = 'Loading preview...'
        self._gl_view = None
        self._gl_disabled = False
        if _HAS_OPENGL and _GlMaterialViewport is not None:
            try:
                lay = QVBoxLayout(self)
                lay.setContentsMargins(0, 0, 0, 0)
                self._gl_view = _GlMaterialViewport(self)
                self._gl_view.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents if _PYSIDE6
                    else Qt.WA_TransparentForMouseEvents
                )
                self._gl_view.gl_failed.connect(self._on_gl_failed)
                self._gl_view.hide()
                lay.addWidget(self._gl_view)
            except Exception:
                self._gl_view = None
        self._update_cursor()

    def _use_gl(self) -> bool:
        return (
            self._gl_view is not None
            and not self._gl_disabled
            and self._mode == 'combined'
            and bool(self._tex_paths)
            and self._gl_view.isVisible()
            and self._gl_view.is_gl_ready()
        )

    def _sync_gl_visibility(self):
        if self._gl_view is None:
            return
        want = not self._gl_disabled and self._mode == 'combined' and bool(self._tex_paths)
        if want:
            if not self._gl_view.isVisible():
                self._gl_view.show()
        elif self._gl_view.isVisible():
            self._gl_view.hide()

    def _on_gl_failed(self, _reason: str = ''):
        self._gl_disabled = True
        if self._gl_view is not None:
            self._gl_view.hide()
        self._ensure_cpu_arrays()
        self._rebuild_view()

    def _ensure_cpu_arrays(self):
        if not _HAS_NUMPY or self._tex_arrays or not self._tex_paths:
            return
        for ch in ('basecolor', 'normal', 'roughness', 'metalness', 'ao', 'displacement', 'emissive', 'opacity'):
            p = self._tex_paths.get(ch)
            if p:
                arr = _qimage_to_float_rgb(p)
                if arr is not None:
                    self._tex_arrays[ch] = arr

    def _sync_gl_state(self):
        if self._gl_view is None or self._gl_disabled:
            return
        self._gl_view.set_state(
            self._mode,
            self._tiling,
            self._zoom,
            self._light_yaw,
            self._light_pitch,
            pan_x=self._pan_x,
            pan_y=self._pan_y,
            flip_normal_y=self._flip_normal_y,
            surface=self._surface,
            env_id=self._env_id,
            exposure=self._exposure,
            disp_scale=self._disp_scale,
            cam_yaw=self._cam_yaw,
            cam_pitch=self._cam_pitch,
            cam_dist=self._cam_dist,
            cam_target=tuple(self._cam_target),
        )

    def set_surface(self, surface: str):
        val = str(surface or 'plane').strip().lower()
        if val == self._surface:
            return
        self._surface = val
        self._cam_target = [0.0, 0.0, 0.0]
        self._sync_gl_state()
        self.update()

    def set_env(self, env_id: int):
        val = int(env_id)
        if val == self._env_id:
            return
        self._env_id = val
        self._sync_gl_state()
        self.update()

    def set_exposure(self, ev: float):
        val = max(-2.0, min(2.0, float(ev)))
        if abs(val - self._exposure) < 1e-4:
            return
        self._exposure = val
        self._sync_gl_state()
        self.update()

    def set_disp_scale(self, scale: float):
        val = max(0.0, min(0.15, float(scale)))
        if abs(val - self._disp_scale) < 1e-5:
            return
        self._disp_scale = val
        self._sync_gl_state()
        self.update()

    def set_flip_normal_y(self, flip: bool):
        flag = bool(flip)
        if flag == self._flip_normal_y:
            return
        self._flip_normal_y = flag
        self._sync_gl_state()
        if not self._use_gl() and self._mode == 'combined' and self._tex_arrays:
            self._render_combined()
        self.update()

    def _update_cursor(self):
        if self._mode == 'combined':
            self.setCursor(Qt.CursorShape.OpenHandCursor if _PYSIDE6 else Qt.OpenHandCursor)
        else:
            self.unsetCursor()

    def set_mode(self, mode: str):
        self._mode = mode or 'combined'
        if self._mode != 'combined':
            self._clamp_pan()
        self._update_cursor()
        self._sync_gl_visibility()
        self._rebuild_view()

    def set_tiling(self, tiling: float):
        self._tiling = max(1.0, float(tiling))
        self._sync_gl_state()
        if not self._use_gl() and self._mode == 'combined':
            self._render_combined()
        self.update()

    def set_placeholder(self, text: str):
        self._placeholder_text = text or ''
        if self._gl_view is not None and not self._tex_paths:
            self._gl_view.hide()
        self.update()

    def set_preview_files(self, files: dict[str, str]):
        self._tex_paths = dict(files or {})
        self._channel_pixmaps.clear()
        self._tex_arrays.clear()
        self._sync_gl_visibility()
        if self._gl_view is not None and not self._gl_disabled and self._tex_paths:
            self._gl_view.set_texture_paths(self._tex_paths)
            self._sync_gl_state()
        if _HAS_NUMPY and self._mode == 'combined' and not self._use_gl():
            self._ensure_cpu_arrays()
        self._rebuild_view()

    def _rebuild_view(self):
        self._sync_gl_visibility()
        self._sync_gl_state()
        if not self._use_gl():
            if self._mode == 'combined' and _HAS_NUMPY:
                self._ensure_cpu_arrays()
                if self._tex_arrays:
                    self._render_combined()
            elif self._mode != 'combined' and self._mode in self._tex_paths:
                self._ensure_channel_pixmap(self._mode)
        self.update()

    def shutdown_gl(self):
        if self._gl_view is not None:
            self._gl_view.destroy_gl()

    def _ensure_channel_pixmap(self, ch: str):
        if ch in self._channel_pixmaps:
            return self._channel_pixmaps[ch]
        p = self._tex_paths.get(ch)
        pm = QPixmap(p) if p and os.path.isfile(p) else QPixmap()
        self._channel_pixmaps[ch] = pm
        return pm

    def _render_combined(self, max_size: int = 1024):
        if not _HAS_NUMPY or not self._tex_arrays:
            self._combined_image = QImage()
            return
        self._combined_image = render_flat_material_qimage(
            self._tex_arrays,
            light_yaw=self._light_yaw,
            light_pitch=self._light_pitch,
            tiling=self._tiling,
            max_size=max_size,
            flip_normal_y=self._flip_normal_y,
        )

    def _clamp_pan(self):
        lim = max(0.0, 0.5 - 0.5 / max(1.0, self._zoom))
        self._pan_x = max(-lim, min(lim, self._pan_x))
        self._pan_y = max(-lim, min(lim, self._pan_y))

    def wheelEvent(self, event):
        delta = event.angleDelta().y() if hasattr(event, 'angleDelta') else 0
        if delta:
            if self._mode == 'combined' and self._surface != 'plane' and self._use_gl():
                step = 0.90 if delta > 0 else 1.11
                self._cam_dist = max(1.5, min(4.8, self._cam_dist * step))
                self._sync_gl_state()
                self.update()
            else:
                step = 1.15 if delta > 0 else (1.0 / 1.15)
                self._zoom = max(1.0, min(6.0, self._zoom * step))
                if not (self._mode == 'combined' and self._use_gl()):
                    self._clamp_pan()
                self._sync_gl_state()
                self.update()
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event):
        left = Qt.MouseButton.LeftButton if _PYSIDE6 else Qt.LeftButton
        right = Qt.MouseButton.RightButton if _PYSIDE6 else Qt.RightButton
        mid = Qt.MouseButton.MiddleButton if _PYSIDE6 else Qt.MiddleButton
        shift = Qt.KeyboardModifier.ShiftModifier if _PYSIDE6 else Qt.ShiftModifier
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        is_3d = self._mode == 'combined' and self._surface != 'plane' and self._use_gl()
        if is_3d:
            if event.button() == mid:
                self._pan_pos = pos
                self._pan_is_3d = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor if _PYSIDE6 else Qt.ClosedHandCursor)
                event.accept()
                return
            if event.button() == right or (event.button() == left and bool(event.modifiers() & shift)):
                self._env_drag_pos = pos
                self.setCursor(Qt.CursorShape.ClosedHandCursor if _PYSIDE6 else Qt.ClosedHandCursor)
                event.accept()
                return
            if event.button() == left:
                self._drag_pos = pos
                self.setCursor(Qt.CursorShape.ClosedHandCursor if _PYSIDE6 else Qt.ClosedHandCursor)
                event.accept()
                return
            super().mousePressEvent(event)
            return
        gl_plane = self._mode == 'combined' and self._use_gl()
        if (event.button() == mid and (gl_plane or self._zoom > 1.01)) or (event.button() == right and self._zoom > 1.01):
            self._pan_pos = pos
            self._pan_is_3d = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor if _PYSIDE6 else Qt.ClosedHandCursor)
            event.accept()
            return
        if self._mode == 'combined' and event.button() == left:
            self._drag_pos = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor if _PYSIDE6 else Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        if self._pan_pos is not None:
            dx = pos.x() - self._pan_pos.x()
            dy = pos.y() - self._pan_pos.y()
            self._pan_pos = pos
            if self._pan_is_3d:
                cy, sy = math.cos(self._cam_yaw), math.sin(self._cam_yaw)
                cp, sp = math.cos(self._cam_pitch), math.sin(self._cam_pitch)
                scale = self._cam_dist * 0.0022
                # Right = (cy, 0, -sy), Up = (-sp*sy, cp, -sp*cy)
                tx = self._cam_target[0] + (-cy * dx + (-sp * sy) * dy) * scale
                ty = self._cam_target[1] + (cp * dy) * scale
                tz = self._cam_target[2] + (sy * dx + (-sp * cy) * dy) * scale
                self._cam_target[0] = max(-2.5, min(2.5, tx))
                self._cam_target[1] = max(-2.5, min(2.5, ty))
                self._cam_target[2] = max(-2.5, min(2.5, tz))
            else:
                side = max(64.0, float(min(self.width(), self.height()) - 12))
                self._pan_x -= dx / (side * self._zoom)
                self._pan_y -= dy / (side * self._zoom)
                if not (self._mode == 'combined' and self._use_gl()):
                    self._clamp_pan()
            self._sync_gl_state()
            self.update()
            event.accept()
            return
        if self._env_drag_pos is not None and self._mode == 'combined':
            dx = pos.x() - self._env_drag_pos.x()
            dy = pos.y() - self._env_drag_pos.y()
            self._env_drag_pos = pos
            self._light_yaw += dx * 0.012
            self._light_pitch -= dy * 0.012
            self._sync_gl_state()
            self.update()
            event.accept()
            return
        if self._drag_pos is not None and self._mode == 'combined':
            dx = pos.x() - self._drag_pos.x()
            dy = pos.y() - self._drag_pos.y()
            self._drag_pos = pos
            if self._surface != 'plane' and self._use_gl():
                self._cam_yaw = (self._cam_yaw - dx * 0.012) % (2.0 * math.pi)
                self._cam_pitch = max(-1.35, min(1.35, self._cam_pitch + dy * 0.012))
                self._sync_gl_state()
                self.update()
            else:
                self._light_yaw += dx * 0.012
                self._light_pitch -= dy * 0.012
                if self._use_gl():
                    self._sync_gl_state()
                    self.update()
                elif _HAS_NUMPY:
                    if not self._cpu_drag_timer.isActive():
                        self._cpu_drag_timer.start()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def _on_cpu_drag_tick(self):
        if self._mode == 'combined' and not self._use_gl() and _HAS_NUMPY:
            self._render_combined(max_size=384)
            self.update()

    def mouseReleaseEvent(self, event):
        if self._pan_pos is not None:
            self._pan_pos = None
            self._pan_is_3d = False
            self._update_cursor()
            event.accept()
            return
        if self._env_drag_pos is not None:
            self._env_drag_pos = None
            self._update_cursor()
            event.accept()
            return
        if self._drag_pos is not None:
            self._drag_pos = None
            self._cpu_drag_timer.stop()
            self._update_cursor()
            if self._mode == 'combined' and not self._use_gl() and _HAS_NUMPY:
                self._render_combined(max_size=1024)
                self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        self._light_yaw = 0.28
        self._light_pitch = 0.28
        self._cam_yaw = 0.52
        self._cam_pitch = 0.32
        self._cam_dist = 2.65
        self._cam_target = [0.0, 0.0, 0.0]
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._rebuild_view()
        event.accept()

    def paintEvent(self, event):
        p = QPainter(self)
        smooth = QPainter.RenderHint.SmoothPixmapTransform if _PYSIDE6 else QPainter.SmoothPixmapTransform
        p.setRenderHint(smooth, True)
        r = self.rect()
        p.fillRect(r, QColor('#15171a'))

        if self._mode == 'combined' and not self._combined_image.isNull():
            side = min(r.width(), r.height()) - 12
            if side > 16:
                x = (r.width() - side) // 2
                y = (r.height() - side) // 2
                if self._zoom > 1.01:
                    iw, ih = self._combined_image.width(), self._combined_image.height()
                    sw = max(1, int(round(iw / self._zoom)))
                    sh = max(1, int(round(ih / self._zoom)))
                    sx = max(0, min(iw - sw, int(round((iw - sw) * 0.5 + self._pan_x * iw))))
                    sy = max(0, min(ih - sh, int(round((ih - sh) * 0.5 + self._pan_y * ih))))
                    src = QRect(sx, sy, sw, sh)
                    p.drawImage(QRect(x, y, side, side), self._combined_image, src)
                else:
                    p.drawImage(QRect(x, y, side, side), self._combined_image)
        else:
            ch = self._mode if self._mode != 'combined' else 'basecolor'
            pm = self._ensure_channel_pixmap(ch) if ch in self._tex_paths else QPixmap()
            if pm.isNull() and self._tex_paths:
                first_ch = next(iter(self._tex_paths.keys()))
                pm = self._ensure_channel_pixmap(first_ch)
            if not pm.isNull():
                side = min(r.width(), r.height()) - 12
                if side > 16:
                    x = (r.width() - side) // 2
                    y = (r.height() - side) // 2
                    tiles = int(round(self._tiling)) if (self._tiling > 1.0 and ch != 'combined') else 1
                    p.save()
                    p.setClipRect(QRect(x, y, side, side))
                    scaled_side = side * max(1.0, self._zoom)
                    ox = (r.width() - scaled_side) * 0.5 - self._pan_x * scaled_side
                    oy = (r.height() - scaled_side) * 0.5 - self._pan_y * scaled_side
                    tile_sz = scaled_side / float(tiles)
                    for ty in range(tiles):
                        for tx in range(tiles):
                            p.drawPixmap(
                                QRect(
                                    int(round(ox + tx * tile_sz)),
                                    int(round(oy + ty * tile_sz)),
                                    int(math.ceil(tile_sz)),
                                    int(math.ceil(tile_sz)),
                                ),
                                pm,
                            )
                    p.restore()
            else:
                p.setPen(QColor(theme.text_muted))
                align = Qt.AlignmentFlag.AlignCenter if _PYSIDE6 else Qt.AlignCenter
                p.drawText(r, align, self._placeholder_text or 'No preview available')
        p.end()


class SbsarEditorDialog(QDialog):
    """Floating two-pane SBSAR parameter editor with live Combined/2D preview & Bake CTA."""

    bake_requested = Signal(object, dict)  # (AssetEntry, opts_dict)

    def __init__(self, parent=None, default_maps=None):
        if _PYSIDE6:
            win_flag = (
                Qt.WindowType.Window
                | Qt.WindowType.WindowMinimizeButtonHint
                | Qt.WindowType.WindowMaximizeButtonHint
                | Qt.WindowType.WindowCloseButtonHint
            )
        else:
            win_flag = (
                Qt.Window
                | Qt.WindowMinimizeButtonHint
                | Qt.WindowMaximizeButtonHint
                | Qt.WindowCloseButtonHint
            )
        super().__init__(parent, win_flag)
        self.setObjectName('SbsarEditorDialog')
        self.setWindowTitle('SBSAR Material Editor')
        self.resize(1280, 820)
        self.setMinimumSize(760, 520)

        self._entry = None
        self._sbsar_path = ''
        self._default_maps = list(default_maps or ('basecolor', 'normal', 'roughness', 'metalness', 'displacement', 'ao', 'arm', 'opacity', 'emissive'))
        self._parm_widgets: dict = {}
        self._map_checks: dict = {}
        self._channel_btns: dict[str, QPushButton] = {}
        self._available_channels: list[str] = []
        self._busy_baking = False

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(150)
        self._preview_timer.timeout.connect(self._request_live_preview)

        self._client = SbsarPreviewClient(self)
        self._client.parms_loaded.connect(self._on_parms_loaded)
        self._client.preview_ready.connect(self._on_preview_ready)

        self._build_ui()
        self.restyle_theme()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.gap_lg, theme.gap_lg, theme.gap_lg, theme.gap_lg)
        root.setSpacing(theme.gap_md)

        splitter = QSplitter(Qt.Orientation.Horizontal if _PYSIDE6 else Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left pane: preview controls + interactive canvas
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, theme.gap_sm, 0)
        left_lay.setSpacing(theme.gap_sm)

        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.setSpacing(theme.gap_xs)
        self._channels_host = QWidget()
        self._channels_layout = QHBoxLayout(self._channels_host)
        self._channels_layout.setContentsMargins(0, 0, 0, 0)
        self._channels_layout.setSpacing(theme.gap_xs)
        top_bar.addWidget(self._channels_host, 1)

        _prev_res_lbl = QLabel('Preview')
        _prev_res_lbl.setStyleSheet(theme.muted_label_style())
        self._preview_res_combo = FitComboBox()
        for px in _PREVIEW_RES_CHOICES:
            self._preview_res_combo.addItem(f'{px}px', px)
        def_idx = self._preview_res_combo.findData(_PREVIEW_RES_PX)
        if def_idx >= 0:
            self._preview_res_combo.setCurrentIndex(def_idx)
        self._preview_res_combo.currentIndexChanged.connect(lambda _i: self._request_live_preview())
        top_bar.addWidget(_prev_res_lbl)
        top_bar.addWidget(self._preview_res_combo)

        _tile_lbl = QLabel('Tile')
        _tile_lbl.setStyleSheet(theme.muted_label_style())
        self._tiling_combo = FitComboBox()
        self._tiling_combo.addItems(['1x', '2x', '3x', '4x'])
        self._tiling_combo.currentTextChanged.connect(
            lambda txt: self._canvas.set_tiling(float((txt or '1x').rstrip('x') or 1))
        )
        top_bar.addWidget(_tile_lbl)
        top_bar.addWidget(self._tiling_combo)
        left_lay.addLayout(top_bar)

        # Compact OpenPBR viewport bar (Surface + HDRI Environment + Exposure + 3D Displacement)
        self._env_bar = QWidget()
        env_lay = QHBoxLayout(self._env_bar)
        env_lay.setContentsMargins(0, 0, 0, 0)
        env_lay.setSpacing(theme.gap_xs)

        _surf_lbl = QLabel('Surface')
        _surf_lbl.setStyleSheet(theme.muted_label_style())
        self._surface_combo = FitComboBox()
        for s_key, s_lbl in _SURFACE_CHOICES:
            self._surface_combo.addItem(s_lbl, s_key)
        self._surface_combo.currentIndexChanged.connect(self._on_surface_changed)
        env_lay.addWidget(_surf_lbl)
        env_lay.addWidget(self._surface_combo)

        _env_lbl = QLabel('Env')
        _env_lbl.setStyleSheet(theme.muted_label_style())
        self._env_combo = FitComboBox()
        for e_id, e_lbl in _ENV_CHOICES:
            self._env_combo.addItem(e_lbl, e_id)
        self._env_combo.currentIndexChanged.connect(
            lambda _i: self._canvas.set_env(int(self._env_combo.currentData() or 0))
        )
        env_lay.addWidget(_env_lbl)
        env_lay.addWidget(self._env_combo)

        _exp_lbl = QLabel('Exp')
        _exp_lbl.setStyleSheet(theme.muted_label_style())
        self._exp_spin = QDoubleSpinBox()
        self._exp_spin.setRange(-2.0, 2.0)
        self._exp_spin.setSingleStep(0.2)
        self._exp_spin.setDecimals(1)
        self._exp_spin.setValue(0.0)
        self._exp_spin.setSuffix(' EV')
        self._exp_spin.setMinimumWidth(68)
        self._exp_spin.valueChanged.connect(lambda v: self._canvas.set_exposure(v))
        env_lay.addWidget(_exp_lbl)
        env_lay.addWidget(self._exp_spin)

        _disp_lbl = QLabel('Disp')
        _disp_lbl.setStyleSheet(theme.muted_label_style())
        self._disp_spin = QDoubleSpinBox()
        self._disp_spin.setRange(0.0, 0.12)
        self._disp_spin.setSingleStep(0.01)
        self._disp_spin.setDecimals(2)
        self._disp_spin.setValue(0.04)
        self._disp_spin.setEnabled(False)
        self._disp_spin.setToolTip('3D mesh height displacement amplitude (active on 3D surfaces)')
        self._disp_spin.setMinimumWidth(64)
        self._disp_spin.valueChanged.connect(lambda v: self._canvas.set_disp_scale(v))
        env_lay.addWidget(_disp_lbl)
        env_lay.addWidget(self._disp_spin)
        env_lay.addStretch(1)
        left_lay.addWidget(self._env_bar)

        self._canvas = SbsarPreviewCanvas()
        left_lay.addWidget(self._canvas, 1)

        self._preview_status = QLabel('Select an SBSAR parameter to preview changes live before baking.')
        self._preview_status.setStyleSheet(theme.muted_label_style())
        left_lay.addWidget(self._preview_status)

        # Right pane: header + scrollable exposed parms + bake settings
        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(theme.gap_sm, 0, 0, 0)
        right_lay.setSpacing(theme.gap_sm)

        self._title_lbl = QLabel('SBSAR Material')
        f = self._title_lbl.font()
        f.setBold(True)
        f.setPointSize(max(11, f.pointSize() + 2))
        self._title_lbl.setFont(f)
        right_lay.addWidget(self._title_lbl)

        self._parms_status = QLabel('')
        self._parms_status.setStyleSheet(theme.muted_label_style())
        self._parms_status.setWordWrap(True)
        right_lay.addWidget(self._parms_status)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame if _PYSIDE6 else QFrame.NoFrame)
        self._parms_host = QWidget()
        self._parms_layout = QVBoxLayout(self._parms_host)
        self._parms_layout.setContentsMargins(0, 0, theme.gap_sm, 0)
        self._parms_layout.setSpacing(theme.gap_xs)
        self._parms_layout.addStretch(1)
        self._scroll.setWidget(self._parms_host)
        right_lay.addWidget(self._scroll, 1)

        # Bake output box
        bake_box = QFrame()
        bake_box.setObjectName('sbsarBakeBox')
        bake_lay = QVBoxLayout(bake_box)
        bake_lay.setContentsMargins(theme.gap_md, theme.gap_sm, theme.gap_md, theme.gap_sm)
        bake_lay.setSpacing(theme.gap_xs)

        cfg = QGridLayout()
        cfg.setContentsMargins(0, 0, 0, 0)
        cfg.setHorizontalSpacing(theme.gap_md)
        cfg.setVerticalSpacing(theme.gap_xs)

        self._res_combo = FitComboBox()
        self._res_combo.addItems(['1K', '2K', '4K', '8K'])
        self._res_combo.setCurrentText('2K')
        _r_lbl = QLabel('Resolution')
        _r_lbl.setStyleSheet(theme.muted_label_style())
        cfg.addWidget(_r_lbl, 0, 0)
        cfg.addWidget(self._res_combo, 0, 1)

        self._variant_edit = QLineEdit()
        self._variant_edit.setPlaceholderText('Optional version (e.g. worn)')
        self._variant_edit.setToolTip(
            'Optional version label saved under this material in the Inspector Versions sidebar '
            '(leave empty for the default version).'
        )
        _v_lbl = QLabel('Version')
        _v_lbl.setStyleSheet(theme.muted_label_style())
        cfg.addWidget(_v_lbl, 0, 2)
        cfg.addWidget(self._variant_edit, 0, 3)
        cfg.setColumnStretch(1, 1)
        cfg.setColumnStretch(3, 2)
        bake_lay.addLayout(cfg)

        maps_grid = QGridLayout()
        maps_grid.setContentsMargins(0, theme.gap_xs, 0, 0)
        maps_grid.setHorizontalSpacing(theme.gap_md)
        maps_grid.setVerticalSpacing(theme.gap_xs)
        def_set = set(self._default_maps)
        for idx, (m_key, m_lbl) in enumerate(PREFERRED_MAP_CHOICES):
            chk = QCheckBox(m_lbl)
            chk.setChecked(m_key in def_set)
            maps_grid.addWidget(chk, idx // 3, idx % 3)
            self._map_checks[m_key] = chk
        bake_lay.addLayout(maps_grid)
        right_lay.addWidget(bake_box)

        # Footer CTA row
        footer = QHBoxLayout()
        footer.setContentsMargins(0, theme.gap_xs, 0, 0)
        footer.setSpacing(theme.gap_sm)
        self._btn_reset = QPushButton('Reset Parms')
        self._btn_reset.clicked.connect(self._reset_parms)
        self._btn_close = QPushButton('Close')
        self._btn_close.clicked.connect(self.close)
        self._btn_bake = QPushButton('Bake Maps')
        self._btn_bake.clicked.connect(self._on_bake_clicked)
        footer.addWidget(self._btn_reset)
        footer.addStretch(1)
        footer.addWidget(self._btn_close)
        footer.addWidget(self._btn_bake)
        right_lay.addLayout(footer)

        right.setMinimumWidth(360)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 7)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([1120, 480])
        root.addWidget(splitter, 1)

        self._rebuild_channel_buttons([])

    def _channel_tab_style(self) -> str:
        return (
            theme.chip_style()
            + f' QPushButton {{ padding: 4px 12px; min-height: 16px; }}'
            + f' QPushButton:checked {{'
            f' background: {theme.accent};'
            f' color: {theme.text_on_accent};'
            f' border: 1px solid {theme.accent_border};'
            f' font-weight: bold;'
            f'}}'
            f' QPushButton:checked:hover {{'
            f' background: {theme.accent_hover};'
            f' border: 1px solid {theme.accent_border};'
            f'}}'
        )

    def restyle_theme(self):
        self.setStyleSheet(
            theme.panel_chrome_qss()
            + f'QDialog#SbsarEditorDialog {{ background-color: {theme.window_bg}; color: {theme.text_primary}; }}'
            f'QFrame#sbsarBakeBox {{ background-color: {theme.card_bg}; border: 1px solid {theme.border_subtle}; border-radius: {theme.card_radius}px; }}'
        )
        self._btn_reset.setStyleSheet(theme.secondary_btn_style())
        self._btn_close.setStyleSheet(theme.secondary_btn_style())
        self._btn_bake.setStyleSheet(theme.primary_btn_style(self.fontMetrics().height()))
        self._preview_status.setStyleSheet(theme.muted_label_style())
        self._parms_status.setStyleSheet(theme.muted_label_style())
        tab_css = self._channel_tab_style()
        for btn in self._channel_btns.values():
            btn.setStyleSheet(tab_css)

    def set_default_maps(self, maps):
        chosen = {str(m).strip().lower() for m in (maps or ()) if m}
        self._default_maps = list(chosen)
        for m_key, chk in self._map_checks.items():
            chk.setChecked(m_key in chosen)

    def set_bake_busy(self, busy: bool, message: str = ''):
        self._busy_baking = bool(busy)
        self._btn_bake.setEnabled(not busy)
        self._btn_bake.setText('Baking Maps...' if busy else 'Bake Maps')
        self._btn_reset.setEnabled(not busy)
        if message:
            self._parms_status.setText(message)

    def open_entry(self, entry):
        self._entry = entry
        sbsar_path = str(((getattr(entry, 'metadata', None) or {}).get('file') or '')).strip()
        self._sbsar_path = sbsar_path
        bname = os.path.basename(sbsar_path) or getattr(entry, 'name', 'SBSAR Material')
        self._title_lbl.setText(bname)
        self._variant_edit.clear()
        self._clear_parms_ui()

        if not sbsar_path or not os.path.isfile(sbsar_path):
            self._parms_status.setText('SBSAR file not found on disk.')
            self._canvas.set_placeholder('SBSAR file missing.')
            return

        self._parms_status.setText('Loading exposed SBSAR parameters...')
        self._preview_status.setText('Loading preview...')
        self._canvas.set_placeholder(f'Cooking {self._current_preview_res()}px preview...')
        for chk in self._map_checks.values():
            chk.setEnabled(False)
            chk.setChecked(False)
            chk.setToolTip('Detecting available SBSAR maps...')
        self._client.request_load(sbsar_path)

    def _clear_parms_ui(self):
        self._parm_widgets.clear()
        while self._parms_layout.count():
            it = self._parms_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

    def _rebuild_channel_buttons(self, channels: list[str]):
        self._channel_btns.clear()
        while self._channels_layout.count():
            it = self._channels_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

        modes = [('combined', 'Combined')] if _HAS_NUMPY else []
        for ch in channels:
            if ch in _PREVIEW_CHANNELS or ch == 'arm':
                modes.append((ch, _CHANNEL_DISPLAY.get(ch, ch.upper())))
        if not modes:
            modes = [('combined', 'Combined'), ('basecolor', 'Base Color')]

        cur_mode = self._canvas._mode
        valid_keys = [k for k, _ in modes]
        if cur_mode not in valid_keys:
            cur_mode = valid_keys[0]
            self._canvas.set_mode(cur_mode)

        tab_css = self._channel_tab_style()
        for key, lbl in modes:
            btn = QPushButton(lbl)
            btn.setCheckable(True)
            btn.setChecked(key == cur_mode)
            btn.setStyleSheet(tab_css)
            btn.clicked.connect(lambda _c=False, k=key: self._select_preview_mode(k))
            self._channels_layout.addWidget(btn)
            self._channel_btns[key] = btn
        self._channels_layout.addStretch(1)

    def _select_preview_mode(self, mode_key: str):
        for k, btn in self._channel_btns.items():
            btn.setChecked(k == mode_key)
        self._canvas.set_mode(mode_key)
        if hasattr(self, '_env_bar') and self._env_bar is not None:
            self._env_bar.setVisible(mode_key == 'combined')

    def _on_surface_changed(self, _idx: int = 0):
        surf = str(self._surface_combo.currentData() or 'plane')
        self._canvas.set_surface(surf)
        if hasattr(self, '_disp_spin') and self._disp_spin is not None:
            self._disp_spin.setEnabled(surf != 'plane')

    def _on_parms_loaded(self, sbsar_path: str, specs: list, channels: list, err: str):
        if _norm_p(sbsar_path) != _norm_p(self._sbsar_path):
            return
        if err:
            self._parms_status.setText(f'Could not inspect parameters: {err}')
            self._preview_status.setText(err)
            for m_key, chk in self._map_checks.items():
                chk.setEnabled(True)
                chk.setChecked(m_key in self._default_maps)
                chk.setToolTip('')
            return
        self._available_channels = list(channels or [])
        avail = {str(ch).strip().lower() for ch in self._available_channels if ch}
        for m_key, chk in self._map_checks.items():
            has_map = (m_key in avail) if avail else (m_key in self._default_maps)
            chk.setEnabled(bool(has_map or not avail))
            chk.setChecked(has_map)
            chk.setToolTip('' if (has_map or not avail) else 'Not exported by this SBSAR')
        self._rebuild_channel_buttons(self._available_channels)
        self._populate_parms_ui(specs or [])
        self._sync_normal_format_flag()
        self._request_live_preview()

    def _sync_normal_format_flag(self):
        flip_y = False
        for name, (spec, getter, _setter) in self._parm_widgets.items():
            low_n = name.lower()
            low_l = str(spec.get('label') or '').lower()
            if 'normal' in low_n and 'format' in low_n or ('normal' in low_l and 'format' in low_l):
                try:
                    val = str(getter() or '').strip().lower()
                except Exception:
                    val = ''
                if 'directx' in val or val in ('dx', '0'):
                    flip_y = True
                elif 'opengl' in val or val in ('gl', '1'):
                    flip_y = False
                break
        self._canvas.set_flip_normal_y(flip_y)

    def _schedule_preview(self):
        self._preview_status.setText('Updating preview...')
        self._preview_timer.start()

    def _current_preview_res(self) -> int:
        val = self._preview_res_combo.currentData()
        return int(val) if val else _PREVIEW_RES_PX

    def _request_live_preview(self):
        if not self._sbsar_path or not os.path.isfile(self._sbsar_path):
            return
        self._sync_normal_format_flag()
        res_px = self._current_preview_res()
        self._preview_status.setText(f'Cooking {res_px}px live preview...')
        self._client.request_preview(
            self._sbsar_path,
            self._collect_overrides(),
            channels=_PREVIEW_CHANNELS,
            res_px=res_px,
        )

    def _on_preview_ready(self, sbsar_path: str, files: dict, elapsed_ms: float, err: str):
        if _norm_p(sbsar_path) != _norm_p(self._sbsar_path):
            return
        if err:
            self._preview_status.setText(f'Preview error: {err}')
            self._canvas.set_placeholder(err)
            return
        self._canvas.set_preview_files(files or {})
        res_px = self._current_preview_res()
        if self._canvas._mode != 'combined':
            hint = f'Live {res_px}px 2D map preview ({elapsed_ms:.0f} ms)'
        elif self._canvas._surface != 'plane':
            hint = f'Live {res_px}px OpenPBR 3D preview ({len(files or {})} maps in {elapsed_ms:.0f} ms) — LMB: orbit, MMB: pan, Right/Shift+LMB: rotate env, Double-click: reset'
        else:
            hint = f'Live {res_px}px OpenPBR preview ({len(files or {})} maps in {elapsed_ms:.0f} ms) — LMB: rotate env, MMB: pan, Double-click: reset'
        self._preview_status.setText(hint)

    def _populate_parms_ui(self, specs: list):
        self._clear_parms_ui()
        items = list(specs or ())
        count = sum(1 for s in items if s.get('kind') != 'folder')
        self._parms_status.setText(
            f'{count} exposed parameter(s) · drag sliders or tweak values for live preview'
            if count else 'No exposed parameters in this SBSAR (output controls still apply).'
        )

        for spec in items:
            kind = spec.get('kind', '')
            if kind == 'folder':
                hdr = QLabel(spec.get('label') or spec.get('name') or '')
                hdr.setStyleSheet(theme.micro_header_style())
                self._parms_layout.addWidget(hdr)
                continue

            name = spec.get('name', '')
            label = spec.get('label', name)
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 1, 0, 1)
            rl.setSpacing(theme.gap_sm)

            lbl = QLabel(label)
            lbl.setMinimumWidth(130)
            lbl.setStyleSheet(theme.muted_label_style())
            rl.addWidget(lbl)

            if kind == 'float':
                mn = float(spec.get('min', 0.0))
                mx = float(spec.get('max', 1.0))
                val = float(spec.get('default', 0.0))
                span = max(1e-5, mx - mn)

                slider = QSlider(Qt.Orientation.Horizontal if _PYSIDE6 else Qt.Horizontal)
                slider.setRange(0, 1000)
                slider.setValue(int(round(max(0.0, min(1.0, (val - mn) / span)) * 1000)))

                spin = QDoubleSpinBox()
                spin.setDecimals(3)
                spin.setRange(min(-1e6, mn), max(1e6, mx))
                spin.setSingleStep(max(0.001, span / 50.0))
                spin.setValue(val)
                spin.setMinimumWidth(78)

                def _on_slider(pos, _sp=spin, _mn=mn, _span=span):
                    _sp.blockSignals(True)
                    _sp.setValue(_mn + (_span * (pos / 1000.0)))
                    _sp.blockSignals(False)
                    self._schedule_preview()

                def _on_spin(v, _sl=slider, _mn=mn, _span=span):
                    _sl.blockSignals(True)
                    _sl.setValue(int(round(max(0.0, min(1.0, (v - _mn) / _span)) * 1000)))
                    _sl.blockSignals(False)
                    self._schedule_preview()

                def _set_flt(v, _sl=slider, _sp=spin, _mn=mn, _span=span):
                    fv = float(v)
                    _sp.blockSignals(True)
                    _sp.setValue(fv)
                    _sp.blockSignals(False)
                    _sl.blockSignals(True)
                    _sl.setValue(int(round(max(0.0, min(1.0, (fv - _mn) / _span)) * 1000)))
                    _sl.blockSignals(False)

                slider.valueChanged.connect(_on_slider)
                spin.valueChanged.connect(_on_spin)
                rl.addWidget(slider, 1)
                rl.addWidget(spin)
                self._parm_widgets[name] = (spec, lambda _sp=spin: float(_sp.value()), _set_flt)

            elif kind == 'int':
                mn = int(spec.get('min', 0))
                mx = int(spec.get('max', 100))
                val = int(spec.get('default', 0))
                spin = QSpinBox()
                spin.setRange(min(-999999, mn), max(999999, mx))
                spin.setValue(val)
                spin.valueChanged.connect(lambda _v: self._schedule_preview())
                rl.addWidget(spin, 1)
                if 'seed' in name.lower() or 'seed' in label.lower():
                    rnd = QPushButton('Random')
                    rnd.setStyleSheet(theme.secondary_btn_style())
                    rnd.clicked.connect(lambda _c=False, _sp=spin, _lo=mn, _hi=mx: _sp.setValue(random.randint(_lo, max(_lo + 1, _hi))))
                    rl.addWidget(rnd)
                self._parm_widgets[name] = (spec, lambda _sp=spin: int(_sp.value()), lambda v, _sp=spin: _sp.setValue(int(v)))

            elif kind == 'toggle':
                chk = QCheckBox('')
                chk.setChecked(bool(spec.get('default', False)))
                chk.stateChanged.connect(lambda _s: self._schedule_preview())
                rl.addWidget(chk, 1)
                self._parm_widgets[name] = (spec, lambda _c=chk: bool(_c.isChecked()), lambda v, _c=chk: _c.setChecked(bool(v)))

            elif kind == 'menu':
                combo = FitComboBox()
                m_items = list(spec.get('menu_items') or ())
                m_labels = list(spec.get('menu_labels') or m_items)
                for it_val, it_lbl in zip(m_items, m_labels):
                    combo.addItem(str(it_lbl), it_val)
                cur = str(spec.get('default', ''))
                idx = combo.findData(cur)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                combo.currentIndexChanged.connect(lambda _i: self._schedule_preview())
                rl.addWidget(combo, 1)

                def _get_menu(_cb=combo):
                    d = _cb.currentData()
                    return d if d is not None else _cb.currentText()

                def _set_menu(v, _cb=combo):
                    i = _cb.findData(str(v))
                    if i >= 0:
                        _cb.setCurrentIndex(i)

                self._parm_widgets[name] = (spec, _get_menu, _set_menu)

            elif kind == 'color':
                dflt = [float(x) for x in (spec.get('default') or [1.0, 1.0, 1.0])]
                state = {'val': list(dflt)}
                btn = QPushButton('')
                btn.setMinimumHeight(22)
                btn.setMaximumWidth(96)

                def _paint_btn(rgb, _b=btn):
                    r = int(max(0.0, min(1.0, rgb[0])) * 255)
                    g = int(max(0.0, min(1.0, rgb[1])) * 255)
                    b = int(max(0.0, min(1.0, rgb[2])) * 255)
                    _b.setStyleSheet(
                        f'background-color: rgb({r},{g},{b}); '
                        f'border: 1px solid {theme.border_subtle}; border-radius: {theme.chip_radius}px;'
                    )

                _paint_btn(dflt)

                def _pick(_checked=False, _st=state, _pb=_paint_btn, _p=btn):
                    cur = _st['val']
                    qc = QColor(
                        int(max(0.0, min(1.0, cur[0])) * 255),
                        int(max(0.0, min(1.0, cur[1])) * 255),
                        int(max(0.0, min(1.0, cur[2])) * 255),
                    )
                    chosen = QColorDialog.getColor(qc, _p, f'Select {label}')
                    if chosen.isValid():
                        nxt = [chosen.redF(), chosen.greenF(), chosen.blueF()]
                        if len(_st['val']) == 4:
                            nxt.append(_st['val'][3])
                        _st['val'] = nxt
                        _pb(nxt)
                        self._schedule_preview()

                def _set_col(v, _st=state, _pb=_paint_btn):
                    _st['val'] = [float(x) for x in (v or [1.0, 1.0, 1.0])]
                    _pb(_st['val'])

                btn.clicked.connect(_pick)
                rl.addWidget(btn, 1)
                self._parm_widgets[name] = (spec, lambda _st=state: list(_st['val']), _set_col)

            self._parms_layout.addWidget(row)
        self._parms_layout.addStretch(1)

    def _reset_parms(self):
        for _name, (spec, _getter, setter) in self._parm_widgets.items():
            try:
                setter(spec.get('default'))
            except Exception:
                pass
        self._request_live_preview()

    def _collect_overrides(self) -> dict:
        overrides = {}
        for name, (spec, getter, _setter) in self._parm_widgets.items():
            cur = getter()
            dflt = spec.get('default')
            if isinstance(cur, list) and isinstance(dflt, list):
                if any(abs(a - b) > 1e-4 for a, b in zip(cur, dflt)):
                    overrides[name] = cur
            elif isinstance(cur, float) and isinstance(dflt, (int, float)):
                if abs(cur - float(dflt)) > 1e-4:
                    overrides[name] = cur
            elif cur != dflt:
                overrides[name] = cur
        return overrides

    def _on_bake_clicked(self):
        if self._entry is None or self._busy_baking:
            return
        selected_maps = [k for k, chk in self._map_checks.items() if chk.isChecked()]
        opts = {
            'resolution': self._res_combo.currentText() or '2K',
            'maps': selected_maps or list(self._default_maps),
            'variant': self._variant_edit.text().strip(),
            'parm_overrides': self._collect_overrides(),
        }
        self.bake_requested.emit(self._entry, opts)

    def closeEvent(self, event):
        self._preview_timer.stop()
        super().closeEvent(event)

    def shutdown(self):
        self._preview_timer.stop()
        if hasattr(self, '_canvas'):
            self._canvas.shutdown_gl()
        self._client.shutdown()

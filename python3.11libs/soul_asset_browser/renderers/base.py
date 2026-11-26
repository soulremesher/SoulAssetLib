import contextlib
import os
import re
from abc import ABC, abstractmethod
from typing import Dict, Optional


class RendererUnavailableError(Exception):
    """The selected renderer's material nodes can't be created in this Houdini
    session — its plugin isn't installed/loaded, or doesn't match this Houdini
    version. Raised before createNode so the UI shows a clear message instead of
    a raw 'Invalid node type name' traceback."""

    def __init__(self, renderer_name: str, node_type: str = ''):
        self.renderer_name = renderer_name
        self.node_type = node_type
        super().__init__(
            "{0} is not loaded — can't create '{1}'. Load the {0} plugin "
            "for this Houdini version.".format(renderer_name, node_type))


class VolumePortNotFound(RendererUnavailableError):
    """The renderer loaded but its material output has no input named as expected — a plugin-version mismatch, not a missing plugin."""

    def __init__(self, renderer_name: str, node_type: str, port: str):
        RendererUnavailableError.__init__(self, renderer_name, node_type)
        self.args = ("{0}'s {1} has no '{2}' input in this plugin version — volume shader not wired."
                     .format(renderer_name, node_type, port),)


def _set_parm(node, name, val):
    with contextlib.suppress(Exception):
        node.parm(name).set(val)


# -----------------------------------------------------------------------
# Canonical PBR channel classification & MaterialX normal-map configuration
# -----------------------------------------------------------------------

#: Single-channel B&W / grayscale / scalar data maps (COPs: Mono, MtlX: float + Raw).
MONO_CHANNELS = frozenset({
    'roughness', 'rough', 'rgh',
    'specular_roughness', 'spec_rough', 'specrough', 'specularroughness',
    'metalness', 'metallic', 'metal', 'met',
    'ao', 'ambientocclusion', 'ambient_occlusion', 'occlusion', 'occ',
    'height', 'hgt', 'displacement', 'disp', 'dp',
    'bump', 'bmp',
    'opacity', 'alpha', 'transparency', 'mask', 'msk', 'cutout',
    'glossiness', 'gloss', 'gls',
    'specular', 'spec', 'spc', 'specularlevel', 'speclevel', 'specularweight',
    'cavity', 'cav',
    'thickness', 'thick', 'thk',
    'sheenopacity', 'sheenweight', 'sheenopac', 'sheenroughness', 'sheenrough',
    'anisotropyangle', 'anisotropyrotation', 'anisorotation', 'anisoangle',
    'anisotropylevel', 'anisotropy', 'aniso', 'anisolevel',
    'scatteringweight', 'coatweight', 'coatroughness',
    'curvature', 'curv', 'fuzzroughness', 'fuzzweight',
})

#: Tangent/object-space normal maps (COPs: RGB + Raw, MtlX: vector3 + Raw + MikkT normalmap).
NORMAL_CHANNELS = frozenset({
    'normal', 'normalgl', 'normaldx', 'nor', 'nrm', 'nrml', 'norm',
    'normalmap', 'normal_map', 'tangent_normal', 'normals', 'bump_normal',
})

#: Packed multi-channel linear RGB data maps (COPs: RGB + Raw, MtlX: color3 + Raw).
PACKED_RGB_DATA_CHANNELS = frozenset({
    'arm', 'orm', 'rma', 'mr', 'mr_packed', 'roughness_ort', 'ort', 'puzzlematte',
})

#: Color maps (COPs: RGB, MtlX: color3 + sRGB/default unless linear EXR/HDR/TX).
COLOR_CHANNELS = frozenset({
    'basecolor', 'base_color', 'basecol', 'albedo', 'diffuse', 'diff', 'color', 'col', 'bc',
    'emissive', 'emission', 'emit', 'glow',
    'translucency', 'sss', 'subsurface', 'subsurfacecolor', 'subsurface_color',
    'transmission', 'trans',
    'sheencolor', 'sheen', 'coatcolor', 'coat_color',
})

_ALL_KNOWN_CHANNELS = (
    MONO_CHANNELS | NORMAL_CHANNELS | PACKED_RGB_DATA_CHANNELS | COLOR_CHANNELS
)

_SKIP_SUFFIX_RE = re.compile(
    r'^(?:\d+k|\d+x\d+|\d{3,4}|lod\d+|udim|tx|v\d+|var\d+|8bit|16bit|32bit)$',
    re.IGNORECASE,
)

#: Houdini 22 node preset recipe for Karma MikkT tangent-space normal maps on mtlxnormalmap.
KARMA_MIKKT_NORMALMAP_RECIPE = 'sidefx::recipe::vop/mtlxnormalmap::karma_mikkt_normal_map'


def detect_channel_from_path(file_path: str) -> str:
    """Return a known lower-case PBR channel token inferred from *file_path*, or ''."""
    if not file_path:
        return ''
    stem = os.path.splitext(os.path.basename(file_path))[0]
    tokens = [t.lower() for t in re.split(r'[_\-\s.]+', stem) if t]
    # Check compound adjacent pairs first (e.g. base_color, ambient_occlusion, normal_map)
    for i in range(len(tokens) - 1, 0, -1):
        pair = f'{tokens[i - 1]}_{tokens[i]}'
        if pair in _ALL_KNOWN_CHANNELS:
            return pair
    # Scan right-to-left skipping resolution/UDIM/LOD tokens (e.g. _4k, _1001, _LOD0)
    for tok in reversed(tokens):
        if tok in _ALL_KNOWN_CHANNELS:
            return tok
        if _SKIP_SUFFIX_RE.match(tok):
            continue
    return ''


def _resolve_channel(channel: str, file_path: str = '') -> str:
    ch = (channel or '').strip().lower()
    if ch in _ALL_KNOWN_CHANNELS:
        return ch
    if file_path:
        inferred = detect_channel_from_path(file_path)
        if inferred:
            return inferred
    return ch


def is_normal_channel(channel: str, file_path: str = '') -> bool:
    """Return True when *channel* / *file_path* represents a normal map."""
    ch = _resolve_channel(channel, file_path)
    return ch in NORMAL_CHANNELS


def is_mono_channel(channel: str, file_path: str = '') -> bool:
    """Return True when *channel* / *file_path* is a single-channel B&W/scalar data map."""
    ch = _resolve_channel(channel, file_path)
    if ch in NORMAL_CHANNELS or ch in COLOR_CHANNELS or ch in PACKED_RGB_DATA_CHANNELS:
        return False
    return ch in MONO_CHANNELS


def mtlx_image_config(channel: str, file_path: str = '', colorspace_override: str = ''):
    """Return ``(signature, filecolorspace)`` for an ``mtlximage`` node.

    - Normal maps: ``('vector3', 'Raw')``
    - B&W / scalar data maps: ``('default', 'Raw')`` (Houdini's ``mtlximage`` token
      for the ``Float`` / ``ND_image_float`` signature)
    - Packed RGB data maps (ARM/ORM/RMA/etc.): ``('color3', 'Raw')``
    - Color maps (or unknown): ``('color3', 'srgb_tx')`` (or ``'Raw'`` for .exr/.hdr/.tx)
    """
    ch = _resolve_channel(channel, file_path)
    if ch in NORMAL_CHANNELS:
        return 'vector3', (colorspace_override or 'Raw')
    if ch in MONO_CHANNELS:
        return 'default', (colorspace_override or 'Raw')
    if ch in PACKED_RGB_DATA_CHANNELS:
        return 'color3', (colorspace_override or 'Raw')
    ext = os.path.splitext(file_path or '')[1].lower()
    default_cs = 'Raw' if ext in ('.exr', '.hdr', '.tx') else 'srgb_tx'
    return 'color3', (colorspace_override or default_cs)


def configure_mtlx_normalmap_mikkt(node) -> bool:
    """Apply the Karma MikkT Normal Map preset to *node* and enable ``karma_mikkt``.

    Uses Houdini 22's built-in ``sidefx::recipe::vop/mtlxnormalmap::karma_mikkt_normal_map``
    node preset recipe when available, falling back to adding the ``Karma`` folder and
    ``karma_mikkt`` toggle spare parameter directly. Sets ``karma_mikkt`` to ``1``.
    """
    if node is None:
        return False
    try:
        import hou
    except Exception:
        hou = None

    if hou is not None and hasattr(hou, 'data') and hasattr(hou.data, 'applyNodePresetRecipe'):
        with contextlib.suppress(Exception):
            hou.data.applyNodePresetRecipe(KARMA_MIKKT_NORMALMAP_RECIPE, node)

    p_mikkt = node.parm('karma_mikkt')
    if p_mikkt is None and hou is not None:
        with contextlib.suppress(Exception):
            ptg = node.parmTemplateGroup()
            if ptg.find('karma_mikkt') is None:
                karma_folder = hou.FolderParmTemplate(
                    'materialx_1', 'Karma', folder_type=hou.folderType.Tabs
                )
                karma_folder.addParmTemplate(
                    hou.ToggleParmTemplate(
                        'karma_mikkt', 'MikkT Tangent Space', default_value=True
                    )
                )
                ptg.append(karma_folder)
                node.setParmTemplateGroup(ptg)
            p_mikkt = node.parm('karma_mikkt')

    if p_mikkt is not None:
        with contextlib.suppress(Exception):
            p_mikkt.set(1)
            return True
    return False


_TEX_NAME_FROM_FILE = False


def set_tex_name_from_file(enabled: bool):
    global _TEX_NAME_FROM_FILE
    _TEX_NAME_FROM_FILE = bool(enabled)


def tex_node_name(channel: str, path: str = '') -> str:
    """Node name for a texture channel — the channel key by default, the
    texture's file stem when the Name Texture Nodes After File pref is on."""
    label = channel
    if _TEX_NAME_FROM_FILE and path:
        stem = os.path.splitext(os.path.basename(path))[0]
        if stem:
            label = stem
    name = re.sub(r'[^A-Za-z0-9_]', '_', label)
    if name and name[0].isdigit():
        name = '_' + name
    return name or 'texture'


# Scene units, not a scale factor: import_scale converts a source file's units so
# every format lands at the same physical size, so deriving the radius from it made
# the same plant scatter over 1m from gltf and 0.01m from fbx.
_SSS_RADIUS = 0.01


# OpenPBR parm names are shared verbatim by Redshift and Karma; Octane's differ.
_SCALAR_PARAM_MAP_OPENPBR: Dict[str, str] = {
    'opacity':           'geometry_opacity',
    'base':              'base_weight',
    'diffuse_roughness': 'base_diffuse_roughness',
    'specular':          'specular_weight',
    'specular_IOR':      'specular_ior',
    'specular_roughness':'specular_roughness',
    'thin_walled':       'geometry_thin_walled',
    'transmission':      'transmission_weight',
    'subsurface':        'subsurface_weight',
    'subsurface_scale':  'subsurface_radius',
    'subsurface_anisotropy': 'subsurface_scatter_anisotropy',
    'sheen':             'fuzz_weight',
    'sheen_roughness':   'fuzz_roughness',
    'metalness':         'base_metalness',
    'coat':              'coat_weight',
    'coat_roughness':    'coat_roughness',
    'coat_IOR':          'coat_ior',
    'transmission_depth':      'transmission_depth',
    'transmission_dispersion': 'transmission_dispersion_abbe_number',
    'specular_anisotropy': 'specular_roughness_anisotropy',
    'thin_film_thickness': 'thin_film_thickness',
    'thin_film_IOR':       'thin_film_ior',
}

_COLOR_PARAM_MAP_OPENPBR: Dict[str, str] = {
    'base_color':         'base_color',
    'specular_color':     'specular_color',
    'transmission_color': 'transmission_color',
    'transmission_scatter': 'transmission_scatter',
    'subsurface_color':   'subsurface_color',
    'subsurface_radius':  'subsurface_radius',
    'sheen_color':        'fuzz_color',
    'coat_color':         'coat_color',
}


_MASK_CLASS_CACHE: Dict[str, str] = {}

# classification thresholds — calibrated on real Fab exports 2026-06-07:
# foliage ORT R = 65-80% near-black (cut-out background) vs ~0% for occlusion;
# fraction-based so jpeg noise on a few pixels cannot flip the class
_CHANNEL_EQ_EPS = 8
_CHANNEL_ZERO_EPS = 12
_CLASS_FRACTION = 0.98
_MASK_DARK_VALUE = 32
_MASK_DARK_FRACTION = 0.35


def _scaled_rgb_sample(path: str):
    """32x32 QImage of *path*, or None when unreadable / sequence-tokened.
    Lazy Qt import — hython imports the builders; a module-level QtGui import
    would take all thumbnail rendering down with it."""
    if not path:
        return None
    import re as _re
    up = path.upper()
    # \$F only as a FRAME token — '$F' in path also matches $FAB_LIBRARY_ROOT
    if (_re.search(r'\$F(?![A-Za-z_])', path) or '<UDIM>' in up
            or '%(UDIM)D' in up):
        return None
    # loader-relativized paths arrive $VAR-rooted — expand before statting
    try:
        import hou
        path = hou.text.expandString(path) or path
    except Exception:
        path = os.path.expandvars(path)
    if not os.path.isfile(path):
        return None
    try:
        from PySide6.QtGui import QImageReader
        from PySide6.QtCore import QSize
    except ImportError:
        from PySide2.QtGui import QImageReader
        from PySide2.QtCore import QSize
    reader = QImageReader(path)
    reader.setScaledSize(QSize(32, 32))
    img = reader.read()
    return None if img.isNull() else img


def classify_packed_red(path: str) -> str:
    """'mask' | 'data' | 'unknown' for the R channel of a packed map. Fab gltf
    foliage packs OPACITY into ORT's R (surfaces pack occlusion there) — a mask
    is dominated by its dark cut-out background, occlusion is mostly bright."""
    key = 'packed:' + (os.path.normcase(os.path.abspath(path)) if path else '')
    if key in _MASK_CLASS_CACHE:
        return _MASK_CLASS_CACHE[key]
    result = 'unknown'
    try:
        img = _scaled_rgb_sample(path)
        if img is not None:
            try:
                from PySide6.QtGui import QImage, qRed
            except ImportError:
                from PySide2.QtGui import QImage, qRed
            try:
                fmt = QImage.Format.Format_RGB32
            except AttributeError:
                fmt = QImage.Format_RGB32
            img = img.convertToFormat(fmt)
            total = img.width() * img.height()
            dark = 0
            for y in range(img.height()):
                for x in range(img.width()):
                    if qRed(img.pixel(x, y)) < _MASK_DARK_VALUE:
                        dark += 1
            if total:
                result = ('mask' if dark >= total * _MASK_DARK_FRACTION
                          else 'data')
    except Exception:
        result = 'unknown'
    _MASK_CLASS_CACHE[key] = result
    return result


def classify_mask_image(path: str) -> str:
    """'gray' | 'red' | 'color' | 'unknown', sampled at 32x32. Some vendors (Fab)
    ship scalar masks as RGB images with data only in R — read as-is the engine
    takes luminance (~0.21xR), so builders split R when this says 'red'."""
    key = os.path.normcase(os.path.abspath(path)) if path else ''
    if key in _MASK_CLASS_CACHE:
        return _MASK_CLASS_CACHE[key]
    result = 'unknown'
    try:
        img = _scaled_rgb_sample(path)
        if img is not None:
            try:
                from PySide6.QtGui import QImage, qRed, qGreen, qBlue
            except ImportError:
                from PySide2.QtGui import QImage, qRed, qGreen, qBlue
            if img.isGrayscale():
                result = 'gray'
            else:
                try:
                    fmt = QImage.Format.Format_RGB32
                except AttributeError:
                    fmt = QImage.Format_RGB32
                img = img.convertToFormat(fmt)
                total = img.width() * img.height()
                gray_ok = red_ok = 0
                red_seen = False
                for y in range(img.height()):
                    for x in range(img.width()):
                        px = img.pixel(x, y)
                        r, g, b = qRed(px), qGreen(px), qBlue(px)
                        if (abs(r - g) <= _CHANNEL_EQ_EPS
                                and abs(r - b) <= _CHANNEL_EQ_EPS):
                            gray_ok += 1
                        if g <= _CHANNEL_ZERO_EPS and b <= _CHANNEL_ZERO_EPS:
                            red_ok += 1
                            if r > _CHANNEL_ZERO_EPS:
                                red_seen = True
                if total and gray_ok >= total * _CLASS_FRACTION:
                    result = 'gray'
                elif total and red_ok >= total * _CLASS_FRACTION and red_seen:
                    result = 'red'
                elif total:
                    result = 'color'
    except Exception:
        result = 'unknown'
    _MASK_CLASS_CACHE[key] = result
    return result


class MaterialBuilder(ABC):

    @staticmethod
    def _rgb_components(val):
        """Normalise a metadata colour ({r,g,b} dict, sequence, or scalar) to [r, g, b]."""
        if isinstance(val, dict):
            return [val.get('r', 0.0), val.get('g', 0.0), val.get('b', 0.0)]
        if hasattr(val, '__iter__'):
            return list(val)
        return [val, val, val]

    @staticmethod
    def _set_color_parm(node, parm_base: str, val):
        """Set an RGB color parm from a metadata value ({r,g,b} dict, sequence, or scalar)."""
        if val is None:
            return
        try:
            for comp, suffix in zip(MaterialBuilder._rgb_components(val), ('r', 'g', 'b')):
                p = node.parm(parm_base + suffix)
                if p:
                    p.set(float(comp))
        except Exception:
            pass

    @staticmethod
    def _auto_place(parent, new_node):
        """Place new_node to the right of all existing siblings so they don't stack."""
        siblings = [c for c in parent.children() if c != new_node]
        if not siblings:
            return
        try:
            import hou
            max_x = max(n.position().x() + n.size().x() for n in siblings)
            new_node.setPosition(hou.Vector2(max_x + 0.5, 0))
        except Exception:
            pass

    def _apply_metadata_params(self, shader, ss, scalar_map, color_map):
        """Apply .gsgm standard_surface scalars/colors last so they override defaults."""
        for key, parm_name in scalar_map.items():
            val = ss.get(key)
            if val is not None:
                p = shader.parm(parm_name)
                if p:
                    with contextlib.suppress(Exception):
                        p.set(val)
        for key, parm_base in color_map.items():
            self._set_color_parm(shader, parm_base, ss.get(key))

    @staticmethod
    def _require_node_type(parent, type_name: str, renderer_name: str):
        """Raise RendererUnavailableError if *type_name* can't be created under
        *parent*. Covers a missing plugin, a type invalid in this context, and
        the broken-deploy case where an HDA container (e.g. rs_usd_material_builder)
        is present but its compiled shader/output types are not. Pre-empts
        createNode's raw 'Invalid node type name' so the load skips cleanly."""
        import hou
        cat = parent.childTypeCategory()
        # an unversioned name may not answer to nodeType() while createNode still resolves it (hou_context.hda_type_to_create)
        if hou.nodeType(cat, type_name) is None and not any(
                t == type_name or t.startswith(type_name + '::') for t in cat.nodeTypes()):
            raise RendererUnavailableError(renderer_name, type_name)

    @staticmethod
    def _should_split_mask(path: str, params) -> bool:
        if params and 'opacity_split' in params:
            return bool(params['opacity_split'])
        return classify_mask_image(path) == 'red'

    @staticmethod
    def _add_usd_preview_surface(vopnet, basecolor_path: str, roughness_path: str = '',
                                 base_color=None, opacity_path: str = '',
                                 basecolor_linear: bool = False, opacity=None,
                                 texture_factors=None):
        """Wire UsdPreviewSurface nodes for GL/Storm viewport preview in LOPs.

        Opacity matters here: this surface is published as the universal `surface`
        output, so without it cut-out foliage renders as opaque cards in Solaris
        even though the renderer-native graph masks correctly.
        """
        import hou
        factors = texture_factors or {}
        suboutput = None
        for child in vopnet.children():
            if child.type().name() == 'suboutput':
                suboutput = child
                break
        try:
            preview = vopnet.createNode('usdpreviewsurface', 'preview_surface')
            if opacity is not None:
                _set_parm(preview, 'opacity', opacity)
            st_reader = vopnet.createNode('usdprimvarreader', 'preview_st')
            st_reader.parm('signature').set('float2')
            st_reader.parm('varname').set('st')
            if basecolor_path:
                bc_tex = vopnet.createNode('usduvtexture', 'preview_basecolor')
                bc_tex.parm('file').set(basecolor_path)
                if basecolor_linear:
                    bc_tex.parm('sourceColorSpace').set('raw')
                for value, suffix in zip(MaterialBuilder._rgb_components(
                        factors.get('base_color', 1)), 'rgb'):
                    bc_tex.parm('scale' + suffix).set(value)
                bc_tex.setNamedInput('st', st_reader, 'result')
                preview.setNamedInput('diffuseColor', bc_tex, 'rgb')
            elif base_color is not None:
                for comp, suffix in zip(MaterialBuilder._rgb_components(base_color), ('r', 'g', 'b')):
                    p = preview.parm('diffuseColor' + suffix)
                    if p:
                        p.set(float(comp))
            if roughness_path:
                rg_tex = vopnet.createNode('usduvtexture', 'preview_roughness')
                rg_tex.parm('file').set(roughness_path)
                rg_tex.parm('sourceColorSpace').set('raw')
                rg_tex.parm('scaler').set(factors.get('specular_roughness', 1))
                rg_tex.setNamedInput('st', st_reader, 'result')
                preview.setNamedInput('roughness', rg_tex, 'r')
            if opacity_path:
                op_tex = vopnet.createNode('usduvtexture', 'preview_opacity')
                op_tex.parm('file').set(opacity_path)
                op_tex.parm('sourceColorSpace').set('raw')
                op_tex.parm('scaler').set(factors.get('opacity', 1))
                op_tex.setNamedInput('st', st_reader, 'result')
                # 'r' covers both a scalar mask and the packed ORT red channel.
                preview.setNamedInput('opacity', op_tex, 'r')
                # Cut-outs must threshold or Storm alpha-blends and sorts wrong.
                # Dark-dominance, not channel equality: a soft grey ramp is not a cut-out.
                if classify_packed_red(opacity_path) == 'mask':
                    p = preview.parm('opacityThreshold')
                    if p:
                        p.set(0.5)
            if suboutput is None:
                suboutput = vopnet.createNode('suboutput', 'preview_output')
            # Reserve slot 0 for the renderer surface and skip occupied displacement slots.
            slot = 1
            while slot < 16 and suboutput.input(slot) is not None:
                slot += 1
            suboutput.setInput(slot, preview, 0)
            name_parm = suboutput.parm('name{}'.format(slot + 1))
            if name_parm is not None:
                name_parm.set('surface')
        except Exception:
            pass

    @staticmethod
    def _layout_usd_preview_surface(vopnet, shader):
        import hou
        preview = vopnet.node('preview_surface')
        if preview is None:
            return
        nodes = vopnet.glob('preview_*')
        vopnet.layoutChildren(nodes)
        material_bottom = min(node.position().y() - node.size().y()
                              for node in vopnet.children() if node not in nodes)
        delta = hou.Vector2(
            shader.position().x() - preview.position().x(),
            material_bottom - max(node.position().y() for node in nodes) - 1.5)
        for node in nodes:
            node.setPosition(node.position() + delta)

    def connect_base_color(self, builder, source, source_output: int = 0):
        """Wire *source* into *builder*'s material shader base-colour input — the
        same port a base-colour texture takes. Returns the shader node, or None
        when this renderer has no shader in *builder*."""
        return None

    @property
    @abstractmethod
    def renderer_name(self) -> str:
        """The display name used to identify this renderer (e.g. 'Redshift')."""
        ...

    @staticmethod
    def suspend_viewport_updates(fn):
        """Decorator for ``build_material`` overrides: build all VOPs under
        Manual update mode, restoring (and thus recooking ONCE) on exit.

        Every VOP created inside a displayed materiallibrary re-translates the
        whole library — a 5-material Solaris multi-drop measured 8.9s of 9.1s
        in Cook before this. Explicit .cook()/geometry() calls still work
        inside the wrapped call.
        """
        import functools

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                import hou
                prev = hou.updateModeSetting()
                hou.setUpdateMode(hou.updateMode.Manual)
            except Exception:
                prev = None
            try:
                return fn(*args, **kwargs)
            finally:
                if prev is not None:
                    try:
                        import hou
                        hou.setUpdateMode(prev)
                    except Exception:
                        pass
        return wrapper

    @abstractmethod
    def build_material(
        self,
        name: str,
        texture_files: Dict[str, str],
        params: Optional[Dict] = None,
        parent=None,
    ):
        """
        Build a PBR material network for the given asset.

        Args:
            name:          Material name — used as the Houdini node/network name.
            texture_files: Dict of channel -> absolute file path
                           e.g. {'basecolor': '/path/x.jpg', 'roughness': '/path/y.jpg'}
            params:        Optional material params from the .gsgm file
                           e.g. {'standard_surface': {'specular': 0.5, 'specular_IOR': 1.48}}
            parent:        If provided, create the material network inside this node.
                           If None, falls back to the active matnet or global /mat.

        Returns:
            The root material node, or None on failure.
        """
        ...

    @abstractmethod
    def build_volume_material(self, name: str, parent=None):
        """Build a density-only volume shader network (VDB imports).

        Returns:
            The root material node, or None on failure.
        """
        ...

    @staticmethod
    def _input_index(node, label: str, renderer_name: str) -> int:
        """Index of *node*'s input whose name (or label) matches — the volume/medium
        ports sit at plugin-version-specific indices, so never hardcode them.
        Redshift/Octane outputs label every port 'Input N'; the name is the real key."""
        for names in (node.inputNames(), node.inputLabels()):
            for i, nm in enumerate(names):
                if nm.lower() == label.lower():
                    return i
        raise VolumePortNotFound(renderer_name, node.type().name(), label)

    @staticmethod
    def _wire_or_destroy(container, wire):
        """Run *wire()*; on a port lookup failure destroy the half-built *container* before re-raising."""
        try:
            wire()
        except RendererUnavailableError:
            with contextlib.suppress(Exception):
                container.destroy()
            raise
        return container

    @abstractmethod
    def build_hdri(self, name: str, hdri_path: str, drop_pos=None):
        """
        Set up a sky/dome light in /obj using the given HDRI file.

        Args:
            name:      Node name for the light.
            hdri_path: Absolute path to the .hdr or .exr file.
            drop_pos: Optional network-editor position for newly created nodes.

        Returns:
            The created light node, or None on failure.
        """
        ...

    #: True when the renderer ignores UsdLuxDomeLight and owns the Solaris HDRI path.
    owns_lop_hdri = False

    def build_hdri_lop(self, name: str, hdri_path: str, stage_node, drop_pos=None):
        """Set up the HDRI environment for a LOP (Solaris) context.

        Only called when :attr:`owns_lop_hdri` is True.

        Returns:
            The node that received the HDRI, or None if nothing was created.
        """
        return None

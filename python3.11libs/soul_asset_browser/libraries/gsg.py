import json
import os
import re
from typing import Dict, List, Optional, Tuple

# Mapping from GSG product codes to human-readable collection names (all asset types).
# Fall back to raw code for any unknown entry.
_COLLECTION_NAMES = {
    # Materials (MC)
    'MC001': 'Everyday Material Collection',
    'MC002': 'Modern Surface Materials',
    'MC005': 'Tech Products',
    'MC007': 'Metals Volume 1',
    'MC009': 'Paper Materials',
    'MC010': 'Terazzo',
    'MC011': 'Wood Volume 1',
    'MC012': 'Wood Veneers',
    'MC013': 'Patterned Canvas',
    'MC014': 'Patterned Plastics',
    'MC015': 'Unfinished Woods',
    'MC016': 'Clay Sculpting',
    'MC018': 'Felt',
    'MC019': 'Architectural Carpets',
    'MC021': 'Clay Rough',
    'MC022': 'Clay Fine',
    'MC023': 'Clay Doh',
    'MC024': 'Leather',
    'MC025': 'Polystyrene',
    'MC026': 'Suede',
    'MC027': 'Colorful Plastic',
    'MC028': 'Fabric',
    'MC029': 'Paracord',
    'MC031': 'Fiberglass',
    'MC032': 'Performance Fabric',
    'MC034': 'Recycled Rubber',
    'MC035': 'Rebonded Foam',
    'MC036': 'Cork',
    'MC037': 'Composite Wood',
    'MC038': 'Recycled Plastic',
    'MC039': 'Recycled Clothing',
    'MC040': 'Craft Soap',
    'MC041': 'Crater Foam',
    'MC042': 'Perforated Metal',
    'MC043': 'Perforated Plastic',
    'MC044': 'Embossed Metal',
    'MC045': 'Embossed Plastic',
    'MC046': 'Carbon',
    'MC048': 'Retroreflector',
    'MC049': 'Craft Paper',
    'MC050': 'Concrete Paver',
    'MC051': 'Marble Tile',
    'MC052': 'Handcrafted Ceramic',
    'MC053': 'Textured Plaster',
    'MC054': '3D Printed Plastic',
    'MC055': 'Paper Mache',
    'MC056': 'Watercolor',
    'MC057': 'Acrylic Paint',
    'MC058': 'Molded Plastic',
    'MC059': 'Stone Tile',
    'MC060': 'Stone Terrazzo',
    'MC061': 'Zellige Tile',
    'MC063': 'Wrinkled Paper',
    'MC064': 'Colorful Abstract',
    'MC065': 'Concrete',
    'MC066': 'Parquet Flooring',
    'MC067': 'Cotton Fabric',
    'MC068': 'Denim Fabric',
    'MC069': 'Linen Fabric',
    'MC070': 'Limewash Paint',
    'MC071': 'Terracotta',
    'MC072': 'Color Wash Pine',
    'MC073': 'White Oak Wood',
    'MC074': 'Packaging',
    'MC075': 'Glass',
    'MC076': 'Liquid',
    'MC077': 'Gemstone',
    'MC078': 'Basic Metal',
    'MC080': 'Sand',
    'MC081': 'Rotary',
    'MC083': 'Gravel',
    'MC086': 'Plywood',
    'MC088': 'Simple Textile',
    # HDRIs (HC) — HC010/HC011 are Area Light Maps stored in the textures folder
    'HC001': 'Commercial Locations',
    'HC002': 'European Holiday',
    'HC003': 'Modern Industrial',
    'HC004': 'Paradise',
    'HC005': 'Pro Studio',
    'HC006': 'Pro Studio Metal Vol. 1',
    'HC007': 'Road Trip',
    'HC008': 'Studio Basics',
    'HC009': 'Ultimate Skies',
    'HC010': 'Area Light Maps Vol. 1',
    'HC011': 'Area Light Maps Vol. 2',
    'HC012': 'Pro Studio Metal Vol. 2',
    'HC013': 'Space',
    'HC015': 'Indoor Creative',
    'HC016': 'Night Skies',
    # Models (MA)
    'MA001': 'Neon Lettersets',
    'MA002': 'Doo-Dads',
    'MA005': 'Everyday Model Pack',
    'MA006': 'Broadcast',
    'MA007': 'FUI',
    'MA008': 'Product Photography Props',
    'MA009': 'Cosmetic Packaging',
    'MA010': 'Packaging',
    'MA011': 'Hand Thrown Pottery',
    'MA013': 'Happy Toolbox \u2014 Icon Models',
    'MA014': 'Happy Toolbox \u2014 Building Block Models',
    'MA015': 'Happy Toolbox \u2014 Weapon Models',
    'MA016': 'Happy Toolbox \u2014 Cloud Models',
    'MA017': 'Happy Toolbox \u2014 Trees Models',
    'MA018': 'Happy Toolbox \u2014 Convenience Models',
    'MA019': 'Happy Toolbox \u2014 City Models',
    'MA020': 'Happy Toolbox \u2014 City Building Models',
    'MA021': 'Happy Toolbox \u2014 Everyday People Models',
    'MA022': 'Happy Toolbox \u2014 Food Models',
    'MA023': 'Happy Toolbox \u2014 Household Models',
    'MA024': 'Happy Toolbox \u2014 Outdoor Adventure Models',
    'MA025': 'Happy Toolbox \u2014 Plants Models',
    'MA026': 'Happy Toolbox \u2014 Schoolhouse Models',
    'MA027': 'Happy Toolbox \u2014 Splash Models',
    'MA028': 'Happy Toolbox \u2014 Workshop Models',
    'MA029': 'Happy Toolbox \u2014 Sports Models',
    'MA032': 'Baseboard Molding',
    'MA033': 'Crown Molding',
    'MA034': 'Living Room',
    'MA035': 'Bioform',
    'MA036': 'Cyc Wall',
    'MA037': 'Geometric Stone',
    'MA038': 'Concrete Block',
    'MA039': 'Product Display Sets',
    'MA040': 'Decor',
    'MA042': 'Glassware',
    # Textures (AL / BC / GC / TC)
    'AL001': 'Area Light Maps Abstract',
    'BC001': 'Bokeh Maps \u2014 Basic',
    'BC002': 'Bokeh Maps \u2014 Fresnel',
    'BC003': 'Bokeh Maps \u2014 Simulated',
    'GC001': 'Gobos \u2014 Abstract',
    'GC002': 'Gobos \u2014 Animated Loops',
    'GC003': 'Gobos \u2014 Caustics',
    'GC004': 'Gobos \u2014 Lines',
    'GC005': 'Gobos \u2014 Plants',
    'GC006': 'Gobos \u2014 Windows',
    'GC007': 'Gobos \u2014 Flashlights',
    'TC001': 'Surface Imperfections \u2014 Scratches',
    'TC002': 'Surface Imperfections \u2014 Smudges',
    'TC003': 'Surface Imperfections \u2014 Crust',
    'TC004': 'Surface Imperfections \u2014 Dry Ink',
    'TC005': 'Surface Imperfections \u2014 Dust',
    'TC006': 'Surface Imperfections \u2014 Copy Machine',
    'TC007': 'Surface Imperfections \u2014 Stains',
    'TC008': 'Surface Imperfections \u2014 Frost',
    'TC011': 'Alphas \u2014 Paper',
    'TC012': 'Surface Imperfections \u2014 Subtle',
    'TC013': 'Alphas \u2014 Grid Pattern Textures',
}

# Product codes whose assets are image sequences (numbered frames, no _preview file).
_SEQUENCE_COLLECTIONS = {'GC002'}

_MODEL_EXTS = {'.bgeo', '.abc', '.fbx', '.obj', '.usd', '.usda', '.usdc', '.usdz'}
_MAP_EXTS = {'.jpg', '.jpeg', '.png', '.tif', '.tiff', '.exr', '.tx'}

# Texture channel suffixes recognised in GSG material filenames
_CHANNEL_SUFFIXES = [
    '_basecolor',
    '_roughness',
    '_normal',
    '_metalness',
    '_metallic',
    '_height',
    '_displacement',
    '_ao',
    '_opacity',
    '_emissive',
    '_specular',
    '_glossiness',
    '_translucency',
    '_sheencolor',
    '_sheenopacity',
    '_sheenroughness',
    '_scatteringweight',
    '_anisotropyangle',
    '_anisotropylevel',
    '_coatcolor',
    '_coatweight',
    '_coatroughness',
    '_puzzlematte',
]


# Reusable GSG parsers — called by the deletable GSG reader (readers/gsg.py),
# which detects both native GSG trees and GSG assets copied into a user library.
def find_gsg_meta(names: List[str], folder_path: str) -> Optional[str]:
    for fname in names:
        if fname.endswith('.gsgm') or fname.endswith('.gsga'):
            return os.path.join(folder_path, fname)
    return None


def parse_gsg_meta_file(meta_path: str) -> Dict:
    with open(meta_path, 'r', encoding='utf-8') as fh:
        metadata = json.load(fh)
    raw_code = metadata.get('productCode', '')
    if raw_code in _COLLECTION_NAMES:
        metadata['collection_label'] = _COLLECTION_NAMES[raw_code]
    if raw_code in _SEQUENCE_COLLECTIONS:
        metadata['is_sequence'] = True
    return metadata


def gsg_material_files(folder_path: str, names: Optional[List[str]] = None) -> Dict[str, str]:
    result: Dict[str, str] = {}
    if names is None:
        try:
            names = os.listdir(folder_path)
        except OSError:
            return result
    for fname in names:
        stem, ext = os.path.splitext(fname.lower())
        if ext not in _MAP_EXTS:
            continue
        for suffix in _CHANNEL_SUFFIXES:
            if stem.endswith(suffix):
                result[suffix.lstrip('_')] = os.path.join(folder_path, fname)
                break
    return result


def gsg_find_preview(folder_path: str, names: Optional[List[str]] = None) -> Optional[str]:
    if names is None:
        names = os.listdir(folder_path)
    for fname in names:
        name_lower = fname.lower()
        if '_preview' in name_lower and os.path.splitext(name_lower)[1] in {'.png', '.jpg', '.jpeg'}:
            return os.path.join(folder_path, fname)
    return None


def gsg_find_sequence_file(folder_path: str, names: Optional[List[str]] = None) -> Tuple[Optional[str], Optional[str]]:
    """Find a numbered image sequence. Returns (sequence_path_with_$F, first_frame_path).

    $F is padded to the frames' actual digit width — GSG gobos (GC002) are
    3-digit (`_000`..`_180`), so a hardcoded $F4 would resolve `_0000` and miss
    every frame."""
    if names is None:
        names = os.listdir(folder_path)
    _SEQ_EXTS = {'.jpg', '.jpeg', '.png', '.exr', '.tif', '.tiff'}
    # Numbered frames only (a stray non-frame still — preview/poster — must not
    # hijack detection), keyed by the LOWEST frame number for the first frame
    # and its padding width.
    numbered = []
    for f in names:
        stem, ext = os.path.splitext(f)
        if ext.lower() not in _SEQ_EXTS:
            continue
        m = re.search(r'(\d+)$', stem)
        if m:
            numbered.append((int(m.group(1)), f, stem, ext, m.start(), m.group(1)))
    if not numbered:
        return None, None
    numbered.sort(key=lambda t: t[0])
    _num, fname, stem, ext, start, digits = numbered[0]
    first_frame = os.path.join(folder_path, fname)
    token = f'$F{len(digits)}' if digits[0] == '0' and len(digits) > 1 else '$F'
    seq_name = stem[:start] + token + ext
    return os.path.join(folder_path, seq_name), first_frame


def gsg_find_main_file(folder_path: str, asset_type: str, names: Optional[List[str]] = None) -> Optional[str]:
    if names is None:
        names = os.listdir(folder_path)
    if asset_type in ('hdri', 'texture'):
        # Prefer .exr > .hdr > .tif/.tiff > .jpg/.jpeg/.png  — skip .rat (Houdini cache)
        candidates: Dict[str, str] = {}
        for fname in names:
            name_lower = fname.lower()
            if name_lower.endswith('.rat') or '_preview' in name_lower:
                continue
            ext = os.path.splitext(name_lower)[1]
            if ext in {'.exr', '.hdr', '.tif', '.tiff', '.jpg', '.jpeg', '.png'}:
                candidates[ext] = os.path.join(folder_path, fname)
        for preferred in ('.exr', '.hdr', '.tif', '.tiff', '.jpg', '.jpeg', '.png'):
            if preferred in candidates:
                return candidates[preferred]

    elif asset_type == 'model':
        files = gsg_model_files(folder_path, names)
        return files[0] if files else None

    return None


def gsg_model_files(folder_path: str, names: Optional[List[str]] = None) -> List[str]:
    """One geometry file per format, in `_GEO_FORMAT_ORDER` (the first is the bare-named card)."""
    from .user import _GEO_FORMAT_ORDER, _format_rank
    if names is None:
        names = os.listdir(folder_path)
    by_ext: Dict[str, str] = {}
    for fname in sorted(names):
        ext = os.path.splitext(fname.lower())[1]
        if ext in _MODEL_EXTS:
            by_ext.setdefault(ext, os.path.join(folder_path, fname))
    return [by_ext[e] for e in sorted(by_ext, key=_format_rank)]


def gsg_asset_files(entry) -> Dict[str, str]:
    if entry.asset_type == 'material':
        return gsg_material_files(entry.folder_path)
    file_path = (entry.metadata or {}).get('file', '')
    return {'file': file_path} if file_path else {}

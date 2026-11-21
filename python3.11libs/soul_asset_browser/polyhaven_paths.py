"""Lightweight shared download paths; no HTTP/TLS imports."""
import re
from pathlib import Path, PurePosixPath

MANIFEST = 'soulassetlib-polyhaven.json'

PREFERRED_MAP_CHOICES = (
    ('basecolor',    'Diffuse / Base Color'),
    ('normal',       'Normal'),
    ('roughness',    'Roughness'),
    ('metalness',    'Metalness'),
    ('displacement', 'Displacement'),
    ('ao',           'AO'),
    ('arm',          'ARM (AO+Rough+Metal)'),
    ('bump',         'Bump'),
    ('specular',     'Specular'),
    ('opacity',      'Opacity / Alpha'),
    ('emissive',     'Emissive'),
)

def safe_relative(value):
    value = str(value).replace('\\', '/')
    path = PurePosixPath(value)
    if (not value or path.is_absolute() or any(p in ('..', '.') for p in value.split('/'))
            or any(not p or re.search(r'[<>:"|?*\x00-\x1f]', p) or p.endswith((' ', '.'))
                   or re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', p, re.I)
                   for p in value.split('/'))):
        raise ValueError('Unsafe asset file path: ' + value)
    return path.as_posix()


def local_path(folder, relative):
    root = Path(folder).resolve()
    target = root.joinpath(*PurePosixPath(safe_relative(relative)).parts)
    if not target.resolve().is_relative_to(root):
        raise ValueError('Asset path leaves its download folder.')
    return target

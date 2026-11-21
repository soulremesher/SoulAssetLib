"""Ramp interpolation for loaded colour palettes.

The panel offers the full Houdini basis set; each ramp node also gets its
per-key `*interp` parm written from it.
"""

DEFAULT = 'linear'

ITEMS = (
    ('Constant ramp',       'constant'),
    ('Linear ramp',         'linear'),
    ('Catmull-Rom ramp',    'catmull-rom'),
    ('Monotone Cubic ramp', 'monotonecubic'),
    ('Bezier ramp',         'bezier'),
    ('B-Spline ramp',       'bspline'),
    ('Hermite ramp',        'hermite'),
)

VALUES = tuple(value for _, value in ITEMS)

# Index into the `*interp` menu every ramp node exposes
# (constant, linear, catmull-rom, monotonecubic, bezier, bspline, hermite).
_BASIS = {value: i for i, (_, value) in enumerate(ITEMS)}


def basis_index(value: str) -> int:
    return _BASIS.get(value, _BASIS[DEFAULT])


def positions(n: int, value: str) -> list:
    """Evenly spaced ramp key positions.

    Constant holds a colour from its key to the next one, so it needs equal-width
    bands instead: at the usual 0..1 spread the last colour would only ever show
    at the single point u == 1 and the first would take a double band.
    """
    if n <= 1:
        return [0.0]
    if value == 'constant':
        step = 1.0 / float(n)
        return [i * step for i in range(n)]
    return [i / float(n - 1) for i in range(n)]

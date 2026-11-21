INTERNAL = 'internal'
EXTERNAL = 'external'
DEFAULT = INTERNAL
ITEMS = (
    ('Inside the instancer', INTERNAL),
    ('Separate SOP Create node', EXTERNAL),
)
VALUES = frozenset(value for _, value in ITEMS)

COPY_TO_POINTS = 'copy_to_points'
POINT_INSTANCER = 'point_instancer'
SCATTER_INSTANCES = 'scatter_instances'
DEFAULT = COPY_TO_POINTS
ITEMS = (
    ('Copy to Points', COPY_TO_POINTS),
    ('Point Instancer (H22)', POINT_INSTANCER),
    ('Scatter Instances (H22)', SCATTER_INSTANCES),
)
VALUES = frozenset(value for _, value in ITEMS)

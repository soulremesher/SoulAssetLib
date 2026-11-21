"""Manual updates for SoulAssetLib; no inherited third-party update feed."""
from ._version import __version__


def show_dialog():
    from .message_dialog import message
    message('SoulAssetLib {} uses manual updates.'.format(__version__),
            note='Extract the new package and run install_soulassetlib.py. '
                 'Keep your library configuration and cache when replacing an existing folder.',
            title='SoulAssetLib Updates')

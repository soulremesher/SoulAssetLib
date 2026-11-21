"""First-run path selection. Variables are configured later per library."""

import glob
import os
import re

try:
    from PySide6.QtWidgets import (
        QDialog, QFrame, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
        QLineEdit, QFileDialog, QTableWidget, QTableWidgetItem,
        QAbstractItemView, QHeaderView, QCheckBox,
    )
    from PySide6.QtGui import QFontMetrics, QColor
    from PySide6.QtCore import Qt, QEvent, QTimer
except ImportError:
    from PySide2.QtWidgets import (
        QDialog, QFrame, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
        QLineEdit, QFileDialog, QTableWidget, QTableWidgetItem,
        QAbstractItemView, QHeaderView, QCheckBox,
    )
    from PySide2.QtGui import QFontMetrics, QColor
    from PySide2.QtCore import Qt, QEvent, QTimer

from .libraries.base import _isdir_no_hang, cache_roots_conflict
from .theme import theme
from .ui_helpers import hdr, sep, path_row_layout
from soul_ui_theme import apply_table_style, status_color
from soul_path_utils import path_under

# name-substring → (display tag, read-only, chip). The content reader still does
# the real per-asset detection at scan; this only drives the vendor chip /
# read_only default, so a miss is harmless (the folder is still added, generic).
_VENDOR_HINTS = [
    ('greyscalegorilla', 'Greyscalegorilla', True,  'GSG'),
    ('gsg',              'Greyscalegorilla', True,  'GSG'),
    ('quixel',           'Quixel',           True,  'Quixel'),
    ('megascans',        'Quixel',           True,  'Quixel'),
    ('fab',              'Fab',              True,  'Fab'),
    ('poliigon',         'Poliigon',         False, 'Poliigon'),
    ('dimensiva',        'Dimensiva',        False, 'Dimensiva'),
]

# Whole-word match so a vendor key never trips on an unrelated substring (the
# 'fab' key must not tag a 'Fabric' textures folder). Word edge = a non
# alphanumeric, so 'gsg_textures' and 'Quixel Megascans' still match.
_VENDOR_RE = [(re.compile(r'(?<![a-z0-9])%s(?![a-z0-9])' % re.escape(key)), ro, chip)
              for key, _tag, ro, chip in _VENDOR_HINTS]


def _classify(name: str):
    """Return (read_only, chip) for a subfolder name; chip is '' when unknown."""
    low = name.lower()
    for rx, ro, chip in _VENDOR_RE:
        if rx.search(low):
            return ro, chip
    return False, ''


def _covered_by(path: str, roots) -> bool:
    """True when *path* equals or lies under any of *roots* (normcased paths)."""
    p = os.path.normcase(os.path.normpath(path))
    return any(path_under(p, r) for r in roots)


def _contains_any(path: str, roots) -> bool:
    """True when any of *roots* (normcased) lies strictly under *path*."""
    p = os.path.normcase(os.path.normpath(path))
    return any(r.startswith(p + os.sep) for r in roots)


def _probe_dir(path):
    """(items_inside, has_child_dir) for one folder. Items = non-hidden entries
    directly inside; has_child gates the navigate chevron. Guarded so a single
    unreadable child can't raise out of the populate loop."""
    count = 0
    has_child = False
    try:
        with os.scandir(path) as it:
            for e in it:
                if e.name.startswith('.'):
                    continue
                count += 1
                if not has_child:
                    try:
                        if e.is_dir():
                            has_child = True
                    except OSError:
                        pass
    except OSError:
        return 0, False
    return count, has_child


def _squash(s):
    return re.sub(r'[^a-z0-9]', '', s.lower())


def _disambiguate_labels(found):
    """Retitle same-label roots by the shortest path tail that tells them apart.

    A machine can carry a live and an abandoned sync connection for one provider
    (`SynologyDrive-Work` alongside `SynologyDrive-Work-Old`) — both real
    dirs, so the path dedupe keeps both and the chips read as one word twice.
    """
    labels = [label for label, _ in found]
    out = []
    for label, path in found:
        if labels.count(label) > 1:
            peers = [p for l, p in found if l == label]
            try:
                base = os.path.commonpath(peers)
            except ValueError:      # different drives on Windows — no common root
                base = ''
            tail = os.path.relpath(path, base) if base else path
            # 'Synology Drive - SynologyDrive-Work-Old' stutters and runs wide:
            # the mount name repeats the provider we already printed.
            head, sep, rest = tail.partition('-')
            if sep and rest and _squash(head) == _squash(label):
                tail = rest
            label = '%s - %s' % (label, path if tail == '.' else tail)
        out.append((label, path))
    return out


def detect_providers():
    """Cloud/local sync roots present on this machine, as [(label, path)].

    All probes go through `_isdir_no_hang` so a stale mount can't freeze the
    panel. Returns only roots that resolve; order is stable for display.
    """
    home = os.path.expanduser('~')
    found = []

    def add(label, path):
        if path and _isdir_no_hang(path) and not any(p == path for _, p in found):
            found.append((label, path))

    for info in (os.path.join(home, '.dropbox', 'info.json'),
                 os.path.join(os.environ.get('APPDATA', ''), 'Dropbox', 'info.json'),
                 os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Dropbox', 'info.json')):
        if info and os.path.isfile(info):
            try:
                import json
                with open(info, 'r') as f:
                    data = json.load(f)
                for acct in data.values():
                    add('Dropbox', acct.get('path', ''))
            except Exception:
                pass

    for var in ('OneDrive', 'OneDriveConsumer', 'OneDriveCommercial'):
        add('OneDrive', os.environ.get(var, ''))
    for p in sorted(glob.glob(os.path.join(home, 'Library', 'CloudStorage', 'OneDrive-*'))):
        add('OneDrive', p)

    for p in sorted(glob.glob(os.path.join(home, 'Library', 'CloudStorage', 'GoogleDrive-*', 'My Drive'))):
        add('Google Drive', p)
    if os.name == 'nt':
        for letter in 'GHIJKLMNOPQRSTUVWXYZ':
            add('Google Drive', letter + ':\\My Drive')

    add('iCloud Drive', os.path.join(home, 'Library', 'Mobile Documents', 'com~apple~CloudDocs'))

    for p in sorted(glob.glob(os.path.join(home, 'Library', 'CloudStorage', 'SynologyDrive-*'))):
        add('Synology Drive', p)

    return _disambiguate_labels(found)


_COL_NAME, _COL_CHIP, _COL_COUNT, _COL_CHEV = range(4)


class WelcomeDialog(QDialog):
    """Non-modal first-run setup. Calls `apply_cb(base, remote, selections, variable)` on
    finish, where selections is a list of {'path', 'read_only'} whose paths sit
    under the *scanned* root. When the remote option is on, `base` is the local
    cache root and `remote` is the picked (NAS) folder; otherwise `base` is the
    picked folder and `remote` is ''."""

    def __init__(self, apply_cb, existing_base='', first_run=False, existing_roots=()):
        try:
            import hou
            parent = hou.qt.mainWindow() if hasattr(hou, 'qt') else None
        except Exception:
            parent = None
        # StaysOnTop: the Asset Browser is often a floating panel (its own top-level)
        # that Houdini raises after we show this, leaving setup buried. The folder
        # picker is a modal QFileDialog child of this dialog, so it still draws above.
        super().__init__(parent, Qt.Window | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle('Set Up - Asset Libraries')
        self.setMinimumWidth(theme.dialog_w_lg)
        self._apply_cb = apply_cb
        self._is_first_run = first_run
        # Folders inside an existing library must not be offered again — each
        # would become its own library and every asset would appear twice.
        self._existing_roots = [os.path.normcase(os.path.normpath(p))
                                for p in existing_roots if p]
        self._root = ''           # chosen folder == scan root == $SOULASSETLIB_ASSETS
        self._level = ''          # folder currently listed (root or a descendant)
        self._crumb = []          # [(name, path)] root → current level
        self._checked = {}        # normpath → bool, persists across levels
        self._whole_folder = False  # root has no subdirs → add the root itself
        self._rows = []           # current level: [{item, path, read_only, has_child}]
        self._btn_h = max(theme.toolbar_h_min,
                          QFontMetrics(self.font()).height() + theme.toolbar_h_pad)
        self._build_ui()
        if existing_base:
            self._set_root(existing_base)
        self._update_actions()
        self.adjustSize()
        if self._chips:
            self._chips[0][0].setFocus()
        else:
            self._choose_btn.setFocus()

    def sizeHint(self):
        hint = super().sizeHint()
        width = max(hint.width(), theme.setup_initial_w)
        screen = self.screen()
        if screen is not None:
            width = min(width, screen.availableGeometry().width() - 2 * theme.gap_xl)
        hint.setWidth(width)
        return hint

    # ── construction ──────────────────────────────────────────────────────
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.gap_xl, theme.gap_xl, theme.gap_xl, theme.gap_xl)
        # Three-tier rhythm (UI_SYSTEM §3): a header hugs the body it labels
        # (gap_sm), sibling rows within a group sit prefs_row_gap apart, and
        # sections breathe prefs_section_gap apart. Base spacing is 0 so every
        # gap is explicit; hideable rows live in a uniform-spaced sub-container
        # so their gaps collapse with them (an explicit spacer would not).
        root.setSpacing(0)
        head_body = theme.gap_sm
        row_gap = theme.prefs_row_gap
        section = theme.prefs_section_gap

        heading = ('Add your first asset library' if self._is_first_run
                   else 'Add an asset library')
        root.addWidget(hdr(heading))
        intro = QLabel('Pick a folder, or use a detected cloud location. '
                       'You can include multiple subfolders. If you have '
                       'assets stored in other folders you can add them any '
                       'time in the Libraries tab.')
        intro.setWordWrap(True)
        intro.setStyleSheet(theme.muted_label_style())
        root.addSpacing(head_body)
        root.addWidget(intro)

        # ── Detected cloud locations (lowest-effort path, FIRST) ──────────
        self._chips = []
        providers = detect_providers()
        if providers:
            root.addSpacing(section)
            cloud_lbl = QLabel('Detected cloud locations')
            cloud_lbl.setStyleSheet(theme.subheader_label_style())
            root.addWidget(cloud_lbl)
            chip_row = QHBoxLayout()
            chip_row.setSpacing(theme.gap_sm)
            for label, path in providers:
                chip = QPushButton(label)
                chip.setToolTip(path)
                chip.setCheckable(True)
                chip.setFixedHeight(self._btn_h)
                chip.clicked.connect(lambda _=False, p=path: self._on_chip_clicked(p))
                chip_row.addWidget(chip)
                self._chips.append((chip, os.path.normpath(path)))
            chip_row.addStretch()
            root.addSpacing(head_body)
            root.addLayout(chip_row)

        # ── Manual chooser ────────────────────────────────────────────────
        root.addSpacing(section)
        manual_lbl = QLabel('Or choose a folder' if providers else 'Choose a folder')
        manual_lbl.setStyleSheet(theme.subheader_label_style())
        root.addWidget(manual_lbl)
        self._path_edit = QLineEdit()
        self._path_edit.setPlaceholderText('No folder chosen yet')
        self._path_edit.setFixedHeight(self._btn_h)
        self._path_edit.editingFinished.connect(self._on_path_edited)
        self._choose_btn = QPushButton('Choose a folder…')
        self._choose_btn.setFixedHeight(self._btn_h)
        self._choose_btn.clicked.connect(self._pick_local)
        root.addSpacing(head_body)
        root.addLayout(path_row_layout(self._path_edit, self._choose_btn))

        root.addSpacing(section)
        root.addWidget(sep())

        # ── Folders to add ────────────────────────────────────────────────
        add_lbl = QLabel('Folders to add')
        add_lbl.setStyleSheet(theme.subheader_label_style())
        root.addSpacing(row_gap)
        root.addWidget(add_lbl)

        body = QWidget()
        body_l = QVBoxLayout(body)
        body_l.setContentsMargins(0, 0, 0, 0)
        body_l.setSpacing(row_gap)

        self._drill_hint = QLabel('Tick the folders to add, or double-click a folder to look inside.')
        self._drill_hint.setWordWrap(True)
        self._drill_hint.setStyleSheet(theme.muted_label_style())
        self._drill_hint.setVisible(False)
        body_l.addWidget(self._drill_hint)

        self._crumb_host = QWidget()
        self._crumb_layout = QHBoxLayout(self._crumb_host)
        self._crumb_layout.setContentsMargins(0, 0, 0, 0)
        self._crumb_layout.setSpacing(theme.gap_xs)
        self._crumb_host.setVisible(False)
        body_l.addWidget(self._crumb_host)

        master = QHBoxLayout()
        master.setContentsMargins(0, 0, 0, 0)
        master.setSpacing(theme.gap_sm)
        self._master_lbl = QLabel('')
        self._master_lbl.setStyleSheet(theme.secondary_label_style())
        master.addWidget(self._master_lbl)
        master.addStretch()
        self._select_all = QPushButton('Select all')
        self._select_all.setStyleSheet(theme.link_btn_style())
        self._select_all.setCursor(Qt.PointingHandCursor)
        self._select_all.clicked.connect(lambda: self._select_level(True))
        self._clear_all = QPushButton('Clear')
        self._clear_all.setStyleSheet(theme.link_btn_style())
        self._clear_all.setCursor(Qt.PointingHandCursor)
        self._clear_all.clicked.connect(self._clear_all_checks)
        master.addWidget(self._select_all)
        dot = QLabel('·')
        dot.setStyleSheet(theme.muted_label_style())
        master.addWidget(dot)
        master.addWidget(self._clear_all)
        self._master_host = QWidget()
        self._master_host.setLayout(master)
        self._master_host.setVisible(False)
        body_l.addWidget(self._master_host)

        self._table = QTableWidget(0, 4)
        apply_table_style(self._table, theme)
        self._table.horizontalHeader().setVisible(False)
        self._table.verticalHeader().setVisible(False)
        self._table.setShowGrid(False)
        self._table.setSelectionMode(QAbstractItemView.NoSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setFocusPolicy(Qt.NoFocus)
        thdr = self._table.horizontalHeader()
        thdr.setSectionResizeMode(_COL_NAME, QHeaderView.Stretch)
        thdr.setSectionResizeMode(_COL_CHIP, QHeaderView.Fixed)  # cell widgets don't size ResizeToContents
        thdr.setSectionResizeMode(_COL_COUNT, QHeaderView.ResizeToContents)
        thdr.setSectionResizeMode(_COL_CHEV, QHeaderView.Fixed)
        self._table.setColumnWidth(_COL_CHEV, self._btn_h)
        # Minimum, not fixed: a fixed height leaves the dialog's surplus to the
        # word-wrapped labels above, which reads as the gaps growing (UI_SYSTEM §24).
        self._table.setMinimumHeight(self._btn_h * 8)
        self._table.verticalHeader().setDefaultSectionSize(self._btn_h)
        self._table.itemChanged.connect(self._on_item_changed)
        self._table.itemDoubleClicked.connect(self._on_row_double_clicked)
        self._table.cellClicked.connect(self._on_cell_clicked)
        body_l.addWidget(self._table, 1)

        root.addSpacing(head_body)
        root.addWidget(body, 1)

        # The empty/error/first-open message lives centered INSIDE the list well
        # (an overlay on the table viewport), so the well never reads as a
        # separate sunken box — same container, just no rows.
        self._overlay = QLabel('Choose a folder above to see what’s inside.', self._table)
        self._overlay.setWordWrap(True)
        self._overlay.setAlignment(Qt.AlignCenter)
        self._overlay.setStyleSheet(theme.muted_label_style())
        self._overlay.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._table.installEventFilter(self)

        root.addSpacing(section)
        root.addLayout(self._build_remote_option())

        # ── Footer ────────────────────────────────────────────────────────
        root.addSpacing(section)
        footer = QHBoxLayout()
        footer.setSpacing(theme.gap_sm)
        self._count_lbl = QLabel('')
        self._count_lbl.setStyleSheet(theme.muted_label_style())
        footer.addWidget(self._count_lbl)
        footer.addStretch()
        cancel = QPushButton('Skip for now' if self._is_first_run else 'Cancel')
        cancel.setFixedHeight(self._btn_h)
        cancel.clicked.connect(self.close)
        footer.addWidget(cancel)
        self._add_btn = QPushButton('Add Libraries')
        self._add_btn.setStyleSheet(theme.primary_btn_style())
        self._add_btn.setFixedHeight(self._btn_h)
        self._add_btn.setDefault(True)
        self._add_btn.clicked.connect(self._on_finish)
        footer.addWidget(self._add_btn)
        root.addLayout(footer)

    def _build_remote_option(self):
        """A single toggle: treat the picked folder as a remote source cached
        locally. Disabled until a folder is chosen; the cache field reveals only
        when it's ticked."""
        wrap = QVBoxLayout()
        wrap.setContentsMargins(0, 0, 0, 0)
        wrap.setSpacing(theme.gap_sm)

        self._remote_chk = QCheckBox('Cache files locally  (Optional)')
        self._remote_chk.setEnabled(False)
        self._remote_chk.setToolTip('For folders on a NAS or server — assets '
                                    'copy to a local cache the first time they load.')
        self._remote_chk.toggled.connect(self._on_remote_toggled)
        wrap.addWidget(self._remote_chk)

        self._cache_card = QFrame()
        self._cache_card.setObjectName('remoteCard')
        self._cache_card.setStyleSheet(theme.remote_card_style())
        crl = QVBoxLayout(self._cache_card)
        crl.setContentsMargins(theme.gap_lg, theme.gap_lg, theme.gap_lg, theme.gap_lg)
        crl.setSpacing(theme.gap_sm)
        cache_lbl = QLabel('Local cache folder')
        cache_lbl.setStyleSheet(theme.secondary_label_style())
        crl.addWidget(cache_lbl)
        self._cache_edit = QLineEdit(os.path.normpath(os.path.expanduser('~/Documents/SoulAssetLib_Assets')))
        self._cache_edit.setFixedHeight(self._btn_h)
        self._cache_edit.textChanged.connect(lambda _t: self._update_actions())
        cache_browse = QPushButton('Choose a cache folder…')
        cache_browse.setFixedHeight(self._btn_h)
        cache_browse.clicked.connect(self._pick_cache)
        crl.addLayout(path_row_layout(self._cache_edit, cache_browse))
        self._cache_hint = QLabel('Turns on On-Demand Caching for this machine — '
                                  'you can change this later in Preferences.')
        self._cache_hint.setWordWrap(True)
        self._cache_hint.setStyleSheet(theme.muted_label_style())
        crl.addWidget(self._cache_hint)

        indent = QHBoxLayout()
        indent.setContentsMargins(theme.gap_xl, 0, 0, 0)
        indent.addWidget(self._cache_card)
        self._cache_card.setVisible(False)
        wrap.addLayout(indent)
        return wrap

    # ── root / navigation ─────────────────────────────────────────────────
    def _on_path_edited(self):
        path = self._path_edit.text().strip()
        if path and _isdir_no_hang(path):
            self._set_root(path)

    def _set_root(self, path):
        """Pick a fresh scan root: resets the breadcrumb, the tick model, and
        the remote toggle, then lists the root level."""
        path = os.path.normpath(path)
        if not _isdir_no_hang(path):
            return
        if path == self._root:
            return  # re-selecting the current root (e.g. path-field blur) must not wipe ticks
        self._root = path
        self._checked = {}
        self._whole_folder = False
        # A recognized vendor root (GSG/Quixel/Fab) must be added WHOLE — pre-tick
        # its self-row so the zero-thought path yields one library, not one per subdir.
        if (_classify(os.path.basename(path))[1]
                and not _covered_by(path, self._existing_roots)
                and not _contains_any(path, self._existing_roots)):
            self._checked[path] = True
        self._path_edit.setText(path)
        self._descend_to(path, reset=True)
        self._sync_chip_state()
        self._sync_remote_enabled()
        self._update_actions()
        self.adjustSize()

    def _clear_root(self):
        self._root = ''
        self._level = ''
        self._crumb = []
        self._checked = {}
        self._whole_folder = False
        self._path_edit.clear()
        self._rebuild_crumb()
        self._overlay.setText('Choose a folder above to see what’s inside.')
        self._fill_table([])
        self._drill_hint.setVisible(False)
        self._sync_chip_state()
        self._sync_remote_enabled()
        self._update_actions()
        self.adjustSize()

    def _descend_to(self, path, reset=False):
        """Navigate to `path`, listing its subfolders. `reset` rebuilds the
        breadcrumb from this folder as root; otherwise it appends."""
        path = os.path.normpath(path)
        self._level = path
        name = os.path.basename(path) or path
        if reset:
            self._crumb = [(name, path)]
        else:
            self._crumb.append((name, path))
        self._populate(path)
        self._rebuild_crumb()
        self._update_actions()  # navigating into an empty leaf flips _whole_folder → Add state

    def _go_up(self):
        """One level up: within the tree via the crumb; at the root, the
        parent folder becomes the new root (same as picking it)."""
        if len(self._crumb) > 1:
            self._crumb_jump(len(self._crumb) - 2)
        elif self._root:
            parent = os.path.dirname(os.path.normpath(self._root))
            if parent and parent != os.path.normpath(self._root):
                self._set_root(parent)

    def _crumb_jump(self, index):
        if 0 <= index < len(self._crumb):
            self._crumb = self._crumb[:index + 1]
            self._level = self._crumb[index][1]
            self._populate(self._level)
            self._rebuild_crumb()
            self._update_actions()

    def _on_row_double_clicked(self, item):
        row = item.row()
        if 0 <= row < len(self._rows) and self._rows[row]['has_child']:
            self._descend_to(self._rows[row]['path'])
            self._update_actions()

    def _on_cell_clicked(self, row, col):
        if col == _COL_CHEV and 0 <= row < len(self._rows) and self._rows[row]['has_child']:
            self._descend_to(self._rows[row]['path'])
            self._update_actions()

    # ── cloud chips / remote toggle ───────────────────────────────────────
    def _on_chip_clicked(self, path):
        path = os.path.normpath(path)
        if self._root and os.path.normpath(self._root) == path:
            self._clear_root()
        else:
            self._set_root(path)

    def _sync_chip_state(self):
        cur = os.path.normpath(self._root) if self._root else ''
        for chip, path in self._chips:
            was = chip.blockSignals(True)
            chip.setChecked(path == cur)
            chip.blockSignals(was)

    def _sync_remote_enabled(self):
        """Remote-caching is for a NAS/remote drive — a detected cloud location
        already syncs locally, and there's nothing to cache without a folder."""
        cur = os.path.normpath(self._root) if self._root else ''
        is_cloud = any(path == cur for _, path in self._chips)
        if (is_cloud or not self._root) and self._remote_chk.isChecked():
            self._remote_chk.setChecked(False)
        self._remote_chk.setEnabled(bool(self._root) and not is_cloud)
        self._remote_chk.setToolTip(
            'This cloud folder downloads its files automatically — no extra SoulAssetLib cache needed.'
            if is_cloud else '')

    def _on_remote_toggled(self, checked):
        self._cache_card.setVisible(checked)
        self._update_actions()
        self.adjustSize()

    def _pick_local(self):
        path = QFileDialog.getExistingDirectory(self, 'Select your assets folder', self._root or '')
        if path:
            self._set_root(path)

    def _pick_cache(self):
        path = QFileDialog.getExistingDirectory(self, 'Select a local cache folder',
                                                self._cache_edit.text().strip() or '')
        if path:
            self._cache_edit.setText(os.path.normpath(path))

    # ── folder list ───────────────────────────────────────────────────────
    def _populate(self, level):
        self._drill_hint.setVisible(True)
        subdirs = self._scan_level(level)
        if subdirs is None:
            self._overlay.setText("Can't read this folder. Check permissions or pick another.")
            self._fill_table([])
            self._whole_folder = False
            return
        if not subdirs:
            self._overlay.setText('No subfolders here. This folder will be added on its own.')
            self._fill_table([])
            self._whole_folder = True  # add the current level itself (root or a drilled-into leaf)
            return
        self._whole_folder = False
        self._fill_table(subdirs, level)

    def _refresh_level(self):
        """Redraw the current level so tick-driven coverage (children of a ticked
        folder greying to 'Included') stays in step. Deferred callers use a
        singleShot so the changed item isn't rebuilt inside its own signal."""
        if self._level and self.isVisible():
            self._populate(self._level)

    def _scan_level(self, level):
        """Immediate subdirectories of `level`, or None on a read error."""
        subdirs = []
        try:
            with os.scandir(level) as it:
                for e in it:
                    if e.name.startswith('.'):
                        continue
                    try:
                        if e.is_dir():
                            subdirs.append((e.name, os.path.normpath(e.path)))
                    except OSError:
                        continue
        except OSError:
            return None
        subdirs.sort(key=lambda x: x[0].lower())
        return subdirs

    def _fill_table(self, subdirs, level=None):
        muted = QColor(status_color(theme, 'muted'))
        # Classify once per row up front; the chip column is sized from the
        # chips that actually appear (cell widgets don't drive ResizeToContents).
        classified = [(name, path) + _classify(name) for name, path in subdirs]
        if level is not None and subdirs:
            # Self-row: add the folder being viewed as ONE library — without it,
            # a vendor root (GSG) could only be added fragmented into subdirs.
            base = os.path.basename(level) or level
            classified.insert(0, ('%s  —  this folder' % base, level) + _classify(base))
        chips = [chip for _n, _p, _ro, chip in classified if chip]
        if chips:
            # Parented for font/DPI inheritance only — hide BEFORE the dialog's
            # show() makes orphan children visible at (0,0) over the header.
            probe = QLabel(self)
            probe.hide()
            probe.setStyleSheet(theme.vendor_chip_style())
            chip_w = 0
            for c in chips:
                probe.setText(c)
                chip_w = max(chip_w, probe.sizeHint().width())
            probe.deleteLater()
            self._table.setColumnWidth(_COL_CHIP, chip_w + theme.gap_sm + theme.gap_xl)
        else:
            self._table.setColumnWidth(_COL_CHIP, 0)
        # Ticking a folder implicitly includes everything under it — its
        # descendants must read as included, not as unticked candidates.
        ticked_roots = [os.path.normcase(os.path.normpath(p))
                        for p, v in self._checked.items() if v]
        self._table.blockSignals(True)
        self._table.setRowCount(0)
        self._rows = []
        for name, path, read_only, chip in classified:
            count, has_child = _probe_dir(path)
            is_self = level is not None and path == level
            # The self-row's own tick must not mark ITSELF covered — only a
            # ticked/existing ancestor does.
            _pn = os.path.normcase(os.path.normpath(path))
            _anc = [t for t in ticked_roots if t != _pn] if is_self else ticked_roots
            covered = (_covered_by(path, self._existing_roots)
                       or _covered_by(path, _anc))
            blocked = not covered and _contains_any(path, self._existing_roots)
            n_inside = (sum(1 for x in self._existing_roots
                            if x.startswith(_pn + os.sep)) if blocked else 0)
            if is_self:
                has_child = False  # no chevron into itself
            r = self._table.rowCount()
            self._table.insertRow(r)

            name_item = QTableWidgetItem(name)
            if covered:
                name_item.setFlags(Qt.ItemIsUserCheckable)  # not enabled → greyed, untickable
                name_item.setCheckState(Qt.Checked)
                name_item.setToolTip('Already included — this folder is inside a '
                                     'library you have (or ticked above). Adding it '
                                     'again would duplicate its assets.')
            elif blocked:
                name_item.setFlags(Qt.ItemIsUserCheckable)  # greyed, untickable
                # Partial check = the native "something below is ticked" idiom;
                # the count column carries the why (tooltips go unhovered).
                name_item.setCheckState(Qt.PartiallyChecked)
                name_item.setToolTip('This folder contains a library you already '
                                     'have — adding it would duplicate those assets. '
                                     'Remove the existing library first to add this '
                                     'folder as one library.')
            else:
                name_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                name_item.setCheckState(
                    Qt.Checked if self._checked.get(path, False) else Qt.Unchecked)
            self._table.setItem(r, _COL_NAME, name_item)

            if chip:
                self._table.setCellWidget(r, _COL_CHIP, self._chip_cell(chip, read_only))
            else:
                blank = QTableWidgetItem('')
                blank.setFlags(Qt.ItemIsEnabled)
                self._table.setItem(r, _COL_CHIP, blank)

            count_item = QTableWidgetItem(
                'Added' if covered
                else '{} added inside'.format(n_inside) if blocked
                else '{:,}'.format(count) if count else '')
            count_item.setFlags(Qt.ItemIsEnabled)
            count_item.setForeground(muted)
            count_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._table.setItem(r, _COL_COUNT, count_item)

            chev_item = QTableWidgetItem('' if covered else ('›' if has_child else ''))
            chev_item.setFlags(Qt.ItemIsEnabled)
            chev_item.setForeground(muted)
            chev_item.setTextAlignment(Qt.AlignCenter)
            self._table.setItem(r, _COL_CHEV, chev_item)

            self._rows.append({'item': name_item, 'path': path,
                               'read_only': read_only,
                               'has_child': has_child and not covered,
                               'covered': covered or blocked})
        self._table.blockSignals(False)
        self._overlay.setVisible(not subdirs)
        self._reposition_overlay()
        self._crumb_host.setVisible(bool(self._root))
        self._master_host.setVisible(bool(subdirs))
        self._update_master()

    def showEvent(self, event):
        super().showEvent(event)
        self._reposition_overlay()  # the table has its real size by first show

    def eventFilter(self, obj, event):
        if obj is self._table and event.type() == QEvent.Resize:
            self._reposition_overlay()
        return super().eventFilter(obj, event)

    def _reposition_overlay(self):
        m = theme.gap_xl
        self._overlay.setGeometry(m, m,
                                  max(0, self._table.width() - 2 * m),
                                  max(0, self._table.height() - 2 * m))

    def _chip_cell(self, text, read_only):
        host = QWidget()
        h = QHBoxLayout(host)
        h.setContentsMargins(0, theme.gap_xs, theme.gap_sm, theme.gap_xs)
        h.setSpacing(0)
        chip = QLabel(text)
        chip.setStyleSheet(theme.vendor_chip_style())
        chip.setToolTip('Read-only vendor library' if read_only else 'Recognized vendor')
        h.addStretch()
        h.addWidget(chip)
        return host

    def _rebuild_crumb(self):
        while self._crumb_layout.count():
            w = self._crumb_layout.takeAt(0).widget()
            if w:
                w.deleteLater()
        last = len(self._crumb) - 1
        if self._crumb:
            # Crumb clicks alone were missed as the way back up (2026-08-03).
            up = QPushButton('↑')
            up.setToolTip('Up one level')
            up.setFixedWidth(self._btn_h)
            if last == 0:
                root = os.path.normpath(self._crumb[0][1])
                up.setEnabled(os.path.dirname(root) not in ('', root))
            up.clicked.connect(self._go_up)
            self._crumb_layout.addWidget(up)
            self._crumb_layout.addSpacing(theme.gap_sm)
        for i, (name, _path) in enumerate(self._crumb):
            seg = QLabel(name)
            if i == last:
                seg.setStyleSheet('')
            else:
                seg.setStyleSheet(theme.link_label_style())
                seg.setCursor(Qt.PointingHandCursor)
                seg.mousePressEvent = lambda _e, idx=i: self._crumb_jump(idx)
            self._crumb_layout.addWidget(seg)
            if i != last:
                arrow = QLabel('›')
                arrow.setStyleSheet(theme.muted_label_style())
                self._crumb_layout.addWidget(arrow)
        self._crumb_layout.addStretch()
        self._crumb_host.setVisible(bool(self._crumb))

    # ── selection ─────────────────────────────────────────────────────────
    def _on_item_changed(self, item):
        for r in self._rows:
            if r['item'] is item:
                self._checked[r['path']] = (item.checkState() == Qt.Checked)
                if r['path'] == self._level:
                    # self-row toggled — children flip to/from 'Included'
                    QTimer.singleShot(0, self._refresh_level)
                break
        self._update_master()
        self._update_actions()

    def _select_level(self, on):
        self._table.blockSignals(True)
        for r in self._rows:
            if r.get('covered'):
                continue
            r['item'].setCheckState(Qt.Checked if on else Qt.Unchecked)
            self._checked[r['path']] = on
        self._table.blockSignals(False)
        QTimer.singleShot(0, self._refresh_level)
        self._update_master()
        self._update_actions()

    def _clear_all_checks(self):
        """Clear resets the whole selection, not just the current level — the
        footer count and the Add gate are global, so a per-level clear would
        leave them disagreeing with the master row."""
        self._checked = {}
        self._table.blockSignals(True)
        for r in self._rows:
            if not r.get('covered'):
                r['item'].setCheckState(Qt.Unchecked)
        self._table.blockSignals(False)
        QTimer.singleShot(0, self._refresh_level)
        self._update_master()
        self._update_actions()

    def _update_master(self):
        candidates = [r for r in self._rows if not r.get('covered')]
        total = len(candidates)
        on = sum(1 for r in candidates if self._checked.get(r['path'], False))
        self._master_lbl.setText('{} of {} selected'.format(on, total) if total else '')

    def _effective_picks(self):
        """Ticked paths minus anything covered by an existing library or a
        shallower tick — the libraries that will actually be added."""
        picks = [p for p, v in self._checked.items() if v]
        picks = [p for p in picks
                 if not _covered_by(p, self._existing_roots)
                 and not _contains_any(p, self._existing_roots)]
        picks.sort(key=lambda p: len(os.path.normcase(os.path.normpath(p))))
        kept = []
        for p in picks:
            if not _covered_by(p, [os.path.normcase(os.path.normpath(k)) for k in kept]):
                kept.append(p)
        return kept

    def _checked_total(self):
        return len(self._effective_picks())

    # ── finish ────────────────────────────────────────────────────────────
    def _remote_mode(self):
        return self._remote_chk.isChecked() and bool(self._cache_edit.text().strip())

    def _update_actions(self):
        if hasattr(self, '_asset_root_picker'):
            self._asset_root_picker.set_default_root(
                self._cache_edit.text().strip() if self._remote_chk.isChecked() else self._root,
                replace=self._remote_chk.isChecked())
        n = self._checked_total()
        if self._whole_folder and n == 0:
            n = 1
        word = 'library' if n == 1 else 'libraries'
        self._count_lbl.setText('{} {} selected'.format(n, word) if self._root else '')
        cache_dir = self._cache_edit.text().strip()
        cache_ok = (not self._remote_chk.isChecked()) or bool(cache_dir)
        # local cache first: that's the side the validator realpath's; self._root is the NAS here
        conflict = (cache_roots_conflict(os.path.expanduser(os.path.expandvars(cache_dir)), self._root)
                    if self._remote_mode() else '')
        self._add_btn.setEnabled(bool(self._root) and n > 0 and cache_ok and not conflict)
        self._add_btn.setToolTip('Cannot cache locally: {}.'.format(conflict) if conflict else '')

    def _on_asset_variable_changed(self, variable):
        from .asset_root import resolved_root, is_managed
        if is_managed(variable):
            return
        path = resolved_root(variable)
        if path:
            if self._remote_chk.isChecked():
                self._cache_edit.setText(path)
            else:
                self._set_root(path)

    def _on_finish(self):
        if not self._root:
            return
        # No overlapping libraries: drop picks inside an existing library, and
        # keep only the shallowest of any nested picks (parent covers child).
        kept = self._effective_picks()
        if not kept and self._whole_folder:
            kept = [self._level]  # the empty folder the user is sitting in (root or a drilled-into leaf)
        selections = [{'path': p, 'read_only': _classify(os.path.basename(p))[0]}
                      for p in kept]
        if not selections:
            return
        if self._remote_mode():
            base = os.path.normpath(self._cache_edit.text().strip())
            remote = self._root
        else:
            base = self._root
            remote = ''
        if self._apply_cb(base, remote, selections, None) is False:
            return
        self.close()

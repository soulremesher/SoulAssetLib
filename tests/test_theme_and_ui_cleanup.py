import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))

import hou
from soul_asset_browser.theme import theme, _derive_native_tokens, _new_ui_active
from soul_asset_browser.libraries.base import AssetEntry


class TestThemeAndUiCleanup(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            from PySide2.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def test_new_ui_active_in_h22(self):
        """Houdini 22+ must recognize the modern UI."""
        self.assertTrue(_new_ui_active())

    def test_theme_derive_tokens(self):
        """_derive_native_tokens updates theme variables dynamically."""
        _derive_native_tokens(theme)
        self.assertTrue(bool(theme.window_bg))
        self.assertTrue(bool(theme.button_bg))
        self.assertTrue(bool(theme.accent))
        self.assertTrue(bool(theme.text_primary))
        self.assertTrue(bool(theme.border_field))

        # Check secondary button uses theme variables, not hardcoded slate
        btn_style = theme.secondary_btn_style()
        self.assertIn(theme.button_bg, btn_style)
        self.assertIn(theme.border_field, btn_style)
        self.assertIn(theme.text_primary, btn_style)
        self.assertNotIn('#2d333b', btn_style)

        # Check search field style uses theme border
        search_style = theme.search_field_style()
        self.assertIn(theme.border_field, search_style)

        # Check tab bar style uses text_primary for selected
        tab_style = theme.tab_bar_style()
        self.assertIn(f'color: {theme.text_primary};', tab_style)
        self.assertIn(theme.radius_pill, tab_style)

    def test_soulstory_design_tokens_and_palette_switch(self):
        """SoulStory v2.0 tokens (4-tier ramp, contrast pills, pill radii) update dynamically on dark/light switch."""
        try:
            from PySide6.QtWidgets import QApplication
            from PySide6.QtGui import QPalette, QColor
        except ImportError:
            from PySide2.QtWidgets import QApplication
            from PySide2.QtGui import QPalette, QColor
        from soul_asset_browser.theme import _contrast_ratio

        app = QApplication.instance() or QApplication([])
        before = app.palette()
        try:
            for win_rgb, btn_rgb, hl_rgb in (
                ((20, 20, 20), (32, 32, 36), (98, 81, 168)),
                ((245, 245, 248), (232, 232, 238), (98, 81, 168)),
            ):
                pal = QPalette(before)
                pal.setColor(QPalette.ColorRole.Window, QColor(*win_rgb))
                pal.setColor(QPalette.ColorRole.Button, QColor(*btn_rgb))
                pal.setColor(QPalette.ColorRole.WindowText, QColor(255, 255, 255) if win_rgb[0] < 128 else QColor(9, 9, 9))
                pal.setColor(QPalette.ColorRole.Text, QColor(255, 255, 255) if win_rgb[0] < 128 else QColor(9, 9, 9))
                pal.setColor(QPalette.ColorRole.Highlight, QColor(*hl_rgb))
                app.setPalette(pal)
                theme._last_native_fingerprint = None
                _derive_native_tokens(theme)

                self.assertTrue(bool(theme.surface_hover))
                self.assertTrue(bool(theme.surface_top_edge))
                self.assertTrue(bool(theme.contrast_pill_bg))
                self.assertTrue(bool(theme.contrast_pill_fg))
                self.assertGreaterEqual(
                    _contrast_ratio(QColor(theme.contrast_pill_bg), QColor(theme.contrast_pill_fg)),
                    4.5,
                )
                self.assertIn(theme.contrast_pill_bg, theme.contrast_btn_style())
                self.assertIn(theme.radius_pill, theme.primary_btn_style())
                self.assertIn(theme.radius_pill, theme.chip_style())
        finally:
            app.setPalette(before)
            theme._last_native_fingerprint = None
            _derive_native_tokens(theme)

    def test_search_edit_placeholder_and_icon(self):
        """_SearchEdit has search icon and no emoji in placeholder."""
        from soul_asset_browser.main_panel import _SearchEdit
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            from PySide2.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        se = _SearchEdit()
        self.assertNotIn('🔍', se.placeholderText())
        self.assertEqual(se.placeholderText(), "Search assets… (or type 'tag:')")
        self.assertTrue(hasattr(se, '_search_icon'))
        self.assertIsNotNone(se._search_icon.pixmap())

    def test_preview_panel_tag_editing_and_pills(self):
        """PreviewPanel provides direct tag adding, editing, and removal."""
        from soul_asset_browser.preview_panel import PreviewPanel, _TagPillWidget
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            from PySide2.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        panel = PreviewPanel()
        self.assertTrue(hasattr(panel, 'tag_mutation_requested'))

        entry = AssetEntry(
            name='TestAsset',
            asset_type='model',
            folder_path='C:/assets',
            library='test_lib',
            metadata={'tags': ['wood', 'furniture']}
        )
        entry._filter_tags = {'wood', 'furniture'}

        # Refresh tag pills
        panel._current_entry = entry
        panel._refresh_tag_pills(entry)

        # Verify tags container is visible and has widgets
        self.assertFalse(panel._tags_container.isHidden())
        pill_widgets = panel._tags_container.findChildren(_TagPillWidget)
        self.assertEqual(len(pill_widgets), 2)
        tags_present = {p.tag for p in pill_widgets}
        self.assertEqual(tags_present, {'wood', 'furniture'})

        # Verify pill has a remove button
        pill = pill_widgets[0]
        self.assertTrue(hasattr(pill, '_btn_remove'))
        self.assertEqual(pill._btn_remove.text(), '×')

        # Test empty tags state
        entry_empty = AssetEntry(
            name='EmptyAsset',
            asset_type='model',
            folder_path='C:/assets',
            library='test_lib'
        )
        entry_empty._filter_tags = set()
        panel._current_entry = entry_empty
        panel._refresh_tag_pills(entry_empty)
        self.assertFalse(panel._tags_container.isHidden())
        self.assertEqual(len(panel._tags_container.findChildren(_TagPillWidget)), 0)

    def test_browse_tab_removals(self):
        """Filter tags text box, tag picker, tag edit button, and collection search are removed."""
        from soul_asset_browser.tagging_ui import TaggingMixin
        from soul_asset_browser.tag_index import TagIndex
        try:
            from PySide6.QtCore import QObject
        except ImportError:
            from PySide2.QtCore import QObject
        import tempfile

        tmp = tempfile.mkdtemp()
        class DummyContent(QObject, TaggingMixin):
            def __init__(self):
                super().__init__()
                self._apply_filter = lambda: None
                self._build_tagging(tmp)

        dummy = DummyContent()
        self.assertIsNone(dummy._tag_input)
        self.assertIsNone(dummy._tag_picker)
        self.assertIsNotNone(dummy._tag_store)
        self.assertIsNotNone(dummy._tag_index)

    def test_panel_instantiation(self):
        """AssetBrowserPanel instantiates without NameError (e.g. _MATCH_CONTAINS, _CASE_INSENSITIVE)."""
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            from PySide2.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from soul_asset_browser.main_panel import AssetBrowserPanel
        panel = AssetBrowserPanel()
        try:
            self.assertIsNotNone(panel._content)
            self.assertIsNotNone(panel._content._tag_completer)

            # Verify no square-button / nested-border / min-width-0 regressions
            chrome = theme.panel_chrome_qss()
            self.assertIn('QPushButton {', chrome)
            self.assertIn('QPushButton[iconOnly="true"]', chrome)
            self.assertNotIn('min-width: 0px;', chrome)
            self.assertNotIn('min-width: 0px;', theme.toolbar_btn_style())
            self.assertNotIn('min-width: 0px;', theme.secondary_btn_style())
            self.assertLessEqual(int(theme.radius_pill.rstrip('px')), 10)
            panel.resize(1100, 680)
            panel.show()
            app.processEvents()
            for btn in (
                panel._content._btn_favorites,
                panel._content._btn_reload,
                panel._content._btn_view,
            ):
                self.assertTrue(btn.property('iconOnly'))
                self.assertGreaterEqual(btn.geometry().width(), 24)
            self.assertNotEqual(panel._content._prefs_wrapper.property('role'), 'section_card')
            self.assertNotEqual(panel._content._libs_wrapper.property('role'), 'section_card')
            from soul_asset_browser.ui_helpers import card
            c, _ = card()
            try:
                from PySide6.QtCore import Qt
                wa = Qt.WidgetAttribute.WA_StyledBackground
            except ImportError:
                from PySide2.QtCore import Qt
                wa = Qt.WA_StyledBackground
            self.assertTrue(c.testAttribute(wa))
        finally:
            panel.cleanup_workers()


if __name__ == '__main__':
    unittest.main()

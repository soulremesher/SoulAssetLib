from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))
from soul_asset_browser.image_convert import render
from soul_asset_browser.hdri_preview import jpeg_complete
try:
    import OpenImageIO as oiio
    import numpy as np
except ImportError:
    oiio = None


@unittest.skipIf(oiio is None, 'OpenImageIO is optional')
class ImageConversionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'source.exr'
        image = oiio.ImageBuf(oiio.ImageSpec(32, 16, 3, oiio.FLOAT))
        image.set_pixels(oiio.ROI(0, 32, 0, 16, 0, 1, 0, 3), np.full((16,32,3), 2., dtype=np.float32))
        self.assertTrue(image.write(str(self.source)))

    def test_hdr_preview_is_a_complete_jpeg_at_requested_size(self):
        target = self.root / 'preview.jpg'
        self.assertTrue(render(str(self.source), str(target), width=8, environment=True))
        self.assertTrue(jpeg_complete(target))
        result = oiio.ImageBuf(str(target)).spec()
        self.assertEqual((result.width, result.height), (8, 4))

    def test_png_fallback_leaves_source_unchanged(self):
        before = self.source.read_bytes()
        target = self.root / 'tile.png'
        self.assertTrue(render(str(self.source), str(target), width=16, linear=True))
        self.assertEqual(target.read_bytes()[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(self.source.read_bytes(), before)

    def test_cancellation_does_not_write_output(self):
        target = self.root / 'cancel.png'
        self.assertFalse(render(str(self.source), str(target), abort=lambda: True))
        self.assertFalse(target.exists())

    def test_missing_source_is_reported_as_failure(self):
        target = self.root / 'missing.png'
        self.assertFalse(render(str(self.root / 'missing.exr'), str(target)))
        self.assertFalse(target.exists())

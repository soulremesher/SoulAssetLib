import builtins
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python3.11libs'))
from soul_asset_browser.background_jobs import run_ordered
from soul_pipeline import usd


class CleanupTests(unittest.TestCase):
    def test_jobs_keep_order_and_continue_after_failure(self):
        def process(value):
            if value == 2:
                raise ValueError('bad preview')
        results = list(run_ordered(range(5), process, lambda: False, workers=2))
        self.assertEqual([index for index, _ in results], [1, 2, 3, 4, 5])
        self.assertIsInstance(results[2][1], ValueError)
        self.assertIsNone(results[-1][1])

    def test_cancel_does_not_enumerate_whole_library(self):
        seen = []
        def jobs():
            for value in range(100000):
                seen.append(value)
                yield value
        cancelled = False
        runner = run_ordered(jobs(), lambda value: None, lambda: cancelled, workers=2)
        self.assertEqual(next(runner)[0], 1)
        self.assertLessEqual(len(seen), 4)
        cancelled = True
        self.assertEqual(list(runner), [])
        self.assertLessEqual(len(seen), 4)

    def test_precancelled_work_is_not_started(self):
        def process(value):
            self.fail('Cancelled work started')
        self.assertEqual(list(run_ordered(range(10), process, lambda: True)), [])

    def test_non_usd_collect_does_not_import_usd(self):
        original = builtins.__import__
        def guarded(name, *args, **kwargs):
            if name == 'pxr' or name.startswith('pxr.'):
                raise AssertionError('Plain textures must not load USD')
            return original(name, *args, **kwargs)
        rows = [{'files': ['image.exr']}]
        with patch('builtins.__import__', side_effect=guarded):
            self.assertEqual(usd.expand(iter(rows)), rows)
            usd.rewrite(rows, '.', {'image.exr': 'image.exr'})
            self.assertEqual(usd.repair_copies(rows, [], '.'), [])

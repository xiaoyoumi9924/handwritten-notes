"""Tests for physical paper, ink-bleed, and phone-photo realism simulation."""
from __future__ import annotations

from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

import numpy as np
from PIL import ImageChops

from markdown_to_handwrite.config import ReportConfig
from markdown_to_handwrite.markdown_parser import parse_markdown
from markdown_to_handwrite.photo_sim import simulate_photo_page
from markdown_to_handwrite.renderer import ReportRenderer
from markdown_to_handwrite.web import INTERNAL_CONFIG_PATHS, schema_paths, validate_config


class PhotoSimulationTests(unittest.TestCase):
    def test_default_enables_natural_shadow_and_hides_ui_control(self):
        self.assertEqual(ReportConfig().background.photo_simulation, "scan")
        self.assertNotIn("background.photo_simulation", schema_paths())
        self.assertIn("background.photo_simulation", INTERNAL_CONFIG_PATHS)

    def test_off_mode_is_exact_noop(self):
        config = ReportConfig()
        config.page.dpi = 96
        config.background.photo_simulation = "off"
        renderer = ReportRenderer(config)
        pages = renderer.render(parse_markdown("# 标题\n\n测试正文。"))
        page = pages[0]
        self.assertIs(simulate_photo_page(page, "off", seed=2026, page_index=0), page)

    def test_scan_and_photo_modes_are_reproducible_and_distinct(self):
        blocks = parse_markdown("# 实验记录\n\n测试纸纹、光影与实拍透视效果。Python 3.11。")
        outputs = {}
        for mode in ("off", "scan", "photo"):
            config = ReportConfig()
            config.page.dpi = 110
            config.background.style = "lined"
            config.background.photo_simulation = mode
            config.handwriting.seed = 2026
            renderer = ReportRenderer(config)
            pages = renderer.render(blocks)
            outputs[mode] = pages[0].convert("RGB")

        self.assertIsNotNone(ImageChops.difference(outputs["off"], outputs["scan"]).getbbox())
        self.assertIsNotNone(ImageChops.difference(outputs["scan"], outputs["photo"]).getbbox())

        # Re-running with the same seed reproduces the exact pixels.
        repeat = ReportConfig()
        repeat.page.dpi = 110
        repeat.background.style = "lined"
        repeat.background.photo_simulation = "photo"
        repeat.handwriting.seed = 2026
        repeat_page = ReportRenderer(repeat).render(blocks)[0].convert("RGB")
        self.assertEqual(outputs["photo"].tobytes(), repeat_page.tobytes())

        # Photo mode introduces a matte desk edge around the page corners.
        photo_arr = np.asarray(outputs["photo"])
        off_arr = np.asarray(outputs["off"])
        self.assertLess(float(photo_arr[0, 0].mean()), float(off_arr[0, 0].mean()))

    def test_photo_simulation_works_with_disk_pages_and_validation(self):
        config = ReportConfig()
        config.page.dpi = 96
        config.background.photo_simulation = "scan"
        validate_config(config)
        with TemporaryDirectory() as temp_dir:
            renderer = ReportRenderer(config, page_store_dir=Path(temp_dir))
            pages = renderer.render(parse_markdown("第一页内容。"))
            self.assertEqual(len(pages), 1)
            self.assertEqual(pages[0].size, (renderer.page_w, renderer.page_h))

        bad = ReportConfig()
        bad.background.photo_simulation = "invalid"
        with self.assertRaises(ValueError):
            validate_config(bad)


if __name__ == "__main__":
    unittest.main()

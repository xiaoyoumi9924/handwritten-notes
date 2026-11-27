"""Tests for hand-drawn charts, function curves, and flowcharts."""
from __future__ import annotations

import unittest

from markdown_to_handwrite.config import ReportConfig
from markdown_to_handwrite.markdown_parser import parse_markdown
from markdown_to_handwrite.renderer import ReportRenderer
from markdown_to_handwrite.sketch_chart import (
    is_sketch_code_block,
    parse_chart_spec,
    parse_flowchart_spec,
)


class SketchChartTests(unittest.TestCase):
    def test_language_detection_and_parsers(self):
        self.assertTrue(is_sketch_code_block("chart"))
        self.assertTrue(is_sketch_code_block("plot"))
        self.assertTrue(is_sketch_code_block("flowchart"))
        self.assertTrue(is_sketch_code_block("mermaid"))
        self.assertFalse(is_sketch_code_block("python"))

        func_spec = parse_chart_spec("type: func\nxlim: -3, 3\nfunc: y = sin(x) + 0.5*cos(2*x)\n")
        self.assertEqual(func_spec.kind, "func")
        self.assertGreater(len(func_spec.series[0].xs), 50)

        flow_spec = parse_flowchart_spec("flowchart TD\nA[开始] --> B{电压正常?}\nB -->|是| C(记录数据)\n")
        self.assertEqual(flow_spec.direction, "TD")
        self.assertEqual(flow_spec.nodes["B"].shape, "diamond")
        self.assertEqual(flow_spec.nodes["C"].shape, "rounded")
        self.assertEqual(len(flow_spec.edges), 2)

    def test_renderer_embeds_charts_and_flowcharts_in_markdown(self):
        md = """# 物理实验数据与流程

```chart
type: line
title: 伏安特性曲线
xlabel: U / V
ylabel: I / mA
x: 0, 1, 2, 3, 4, 5
y: 实测值 | 0, 1.9, 4.1, 6.0, 8.2, 10.1
```

```plot
type: func
title: 简谐振动波形
xlim: 0, 6.28
func: sin(x)
```

```flowchart
flowchart LR
A[连接电路] --> B{检查量程}
B -->|正常| C(读取数据)
```
"""
        config = ReportConfig()
        config.page.dpi = 120
        config.background.style = "plain"
        config.background.photo_simulation = "off"
        pages = ReportRenderer(config).render(parse_markdown(md))
        self.assertGreaterEqual(len(pages), 1)
        # Ensure ink pixels were actually drawn on the page.
        extrema = pages[0].convert("L").getextrema()
        self.assertLess(extrema[0], 100)

    def test_invalid_chart_block_falls_back_cleanly(self):
        md = "```chart\nnot valid chart content\n```"
        config = ReportConfig()
        config.page.dpi = 96
        config.background.photo_simulation = "off"
        pages = ReportRenderer(config).render(parse_markdown(md))
        self.assertEqual(len(pages), 1)


if __name__ == "__main__":
    unittest.main()

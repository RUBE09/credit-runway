"""图表交互：共享 tooltip 层、同列高亮、十字线、键盘可达与无 JS 兜底。

设计要点：
- HTML 里继续保留原生 <title>（无 JS 时浏览器自带提示）；
- JS 载入后把 <title> 迁移为 data-tip 并移除 title，避免双层提示；
- 每个柱列只有首元素可获得焦点，避免几十个 tab 停靠点。
"""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
EXAMPLES = ROOT / "examples"
RENDER = ROOT / "engine" / "render_html.py"


class ChartInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        out = Path(cls._tmp.name) / "charts.html"
        command = [sys.executable, str(RENDER),
                   "--health", str(EXAMPLES / "health.json"),
                   "--online", str(EXAMPLES / "online.json"),
                   "--history", str(EXAMPLES / "usage-history.jsonl"),
                   "--output", str(out)]
        cls.proc = subprocess.run(command, capture_output=True, encoding="utf-8",
                                  errors="replace", timeout=120, cwd=str(ROOT))
        cls.html = out.read_text(encoding="utf-8") if out.is_file() else ""

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_tooltip_layer_styles_present(self):
        self.assertIn(".chart-tip{position:fixed", self.html)
        self.assertIn(".chart-tip.is-on{opacity:1}", self.html)
        self.assertIn(".tip-cursor{", self.html)

    def test_native_titles_kept_as_no_js_fallback(self):
        titles = len(re.findall(r"<title>[^<]*</title>", self.html))
        self.assertGreater(titles, 50, "图表数据点应保留原生 title 兜底")

    def test_script_migrates_title_to_data_tip(self):
        self.assertIn("data-tip", self.html)
        self.assertIn("node.removeChild(t)", self.html)
        self.assertIn("tip-target", self.html)

    def test_keyboard_and_touch_support(self):
        self.assertIn("tabindex", self.html)
        self.assertIn("focusin", self.html)
        self.assertIn("pointerdown", self.html)

    def test_column_highlight_only_for_stacked_charts(self):
        self.assertIn(".chart-card svg.has-hot rect.tip-target:not(.is-hot){opacity:.3}", self.html)

    def test_estimate_legend_is_explained(self):
        self.assertIn("估算回填（半透明）", self.html)


if __name__ == "__main__":
    unittest.main()

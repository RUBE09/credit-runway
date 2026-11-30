"""导航、平台联动、移动端与打印。

关键约束：
- 平台联动只在运行时切换 class，DOM 结构与列序不变（判卷测试依赖 9 列表头）；
- 移动端跑道表用纯 CSS 重排，新增 data-label 但不改 td/th 数量；
- 打印时强制亮色令牌并隐藏交互元素。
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


class NavigationAndMobileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        out = Path(cls._tmp.name) / "nav.html"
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

    def test_nav_active_and_back_to_top(self):
        self.assertIn(".section-nav a.is-active{", self.html)
        self.assertIn(".to-top{position:fixed", self.html)
        self.assertIn("返回顶部", self.html)

    def test_platform_linkage_attributes(self):
        self.assertRegex(self.html, r'<article class="card[^"]*"[^>]*data-platform="')
        self.assertRegex(self.html, r'<tr data-platform="')
        self.assertIn('data-platform="WorkBuddy"', self.html)
        self.assertIn("[data-platform].is-linked", self.html)

    def test_mobile_runway_table_reflows_without_dom_change(self):
        self.assertIn("@media(max-width:640px)", self.html)
        self.assertIn(".runway-table{display:block", self.html)
        self.assertIn('data-label="平台"', self.html)
        self.assertIn('data-label="3天到期"', self.html)
        # 表头数量仍为 9（移动端只隐藏 thead，不删列）
        table = self.html.split('<table class="runway-table">', 1)[1].split("</table>", 1)[0]
        self.assertEqual(table.count("<th class=") + table.count("<th>"), 9)

    def test_fold_state_is_persisted(self):
        self.assertIn("signin-stack-folds", self.html)
        self.assertIn("data-fold", self.html)

    def test_print_media_forces_light_tokens(self):
        self.assertIn("@media print{", self.html)
        print_block = self.html.split("@media print{", 1)[1]
        # 打印时以亮色令牌覆盖 :root，且背景不再是深色
        self.assertIn(":root{--bg:", print_block)
        self.assertNotIn("--bg:#080b14", print_block)
        self.assertIn("display:none!important", print_block)

    def test_status_pill_can_jump_to_issues(self):
        self.assertIn("data-jump=\"#issues\"", self.html)
        self.assertIn("spotflash", self.html)


if __name__ == "__main__":
    unittest.main()

"""主题系统：亮色令牌块、三态切换控件、无闪烁引导脚本。

判定口径与 UI 契约一致：
- 暗色为默认令牌，亮色只在 :root[data-theme="light"] 内覆写，其余规则不变；
- 无属性（auto）时用 prefers-color-scheme 媒体查询兜底，保证禁用 JS 也可读；
- 切换控件在最前面同步设置 data-theme，避免首屏闪白。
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


class ThemeSystemTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        out = Path(cls._tmp.name) / "theme.html"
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

    def test_render_ok(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)

    def test_dark_is_default_and_light_overrides_tokens(self):
        self.assertIn(':root{--bg:#080b14;', self.html)
        self.assertIn(':root[data-theme="light"]{', self.html)
        light = self.html.split(':root[data-theme="light"]{', 1)[1].split('}', 1)[0]
        self.assertIn('--card-bg:linear-gradient(180deg,#ffffff', light)
        self.assertIn('--text:#111827', light)

    def test_auto_mode_falls_back_to_media_query(self):
        self.assertIn("@media (prefers-color-scheme: light)", self.html)
        auto = self.html.split("@media (prefers-color-scheme: light){", 1)[1]
        self.assertIn(":root:not([data-theme])", auto)

    def test_three_state_switch_present(self):
        for mode in ("auto", "light", "dark"):
            self.assertIn('data-theme-set="%s"' % mode, self.html)
        self.assertIn('role="group"', self.html)
        self.assertIn('aria-label="配色主题"', self.html)

    def test_theme_applied_before_body(self):
        head = self.html.split("</head>", 1)[0]
        self.assertIn("signin-stack-theme", head)
        self.assertIn("setAttribute('data-theme'", head)

    def test_reduced_motion_rules_survive(self):
        self.assertIn("@media(prefers-reduced-motion:reduce)", self.html)
        self.assertIn(":focus-visible", self.html)


if __name__ == "__main__":
    unittest.main()

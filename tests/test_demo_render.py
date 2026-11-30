"""示例数据端到端：demo 渲染 CLI 必须自包含可跑（不依赖任何本机快照）。"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RENDER = ROOT / "engine" / "render_html.py"
EXAMPLES = ROOT / "examples"


class DemoRenderTests(unittest.TestCase):
    def test_demo_render_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "demo-report.html"
            proc = subprocess.run(
                [sys.executable, str(RENDER),
                 "--health", str(EXAMPLES / "health.json"),
                 "--online", str(EXAMPLES / "online.json"),
                 "--history", str(EXAMPLES / "usage-history.jsonl"),
                 "--output", str(out)],
                capture_output=True, encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertGreater(out.stat().st_size, 150000)


if __name__ == "__main__":
    unittest.main()

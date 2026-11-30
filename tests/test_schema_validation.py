"""schema/ 输入契约与 tools/validate.py 的校验测试（含损坏副本反向验证）。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "schema"
EXAMPLES = ROOT / "examples"
VALIDATE = ROOT / "tools" / "validate.py"

sys.path.insert(0, str(ROOT / "tools"))
import validate as validator  # noqa: E402

ENV = dict(os.environ, PYTHONIOENCODING="utf-8")

SCHEMAS = {
    "health": "health.schema.json",
    "online": "online.schema.json",
    "usage-history": "usage-history.schema.json",
    "pack-state": "pack-state.schema.json",
}


def run_validate(schema_name, data_path):
    return subprocess.run(
        [sys.executable, str(VALIDATE), str(SCHEMA / schema_name), str(data_path)],
        capture_output=True, encoding="utf-8", errors="replace", timeout=60, env=ENV)


class ExampleValidationTests(unittest.TestCase):
    def test_health_example_passes(self):
        proc = run_validate(SCHEMAS["health"], EXAMPLES / "health.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_online_example_passes(self):
        proc = run_validate(SCHEMAS["online"], EXAMPLES / "online.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_usage_history_example_passes(self):
        proc = run_validate(SCHEMAS["usage-history"], EXAMPLES / "usage-history.jsonl")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_pack_state_example_passes(self):
        proc = run_validate(SCHEMAS["pack-state"], EXAMPLES / "pack-state.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_embedded_examples_pass_own_schema(self):
        for name, filename in SCHEMAS.items():
            schema = json.loads((SCHEMA / filename).read_text(encoding="utf-8"))
            embedded = schema.get("examples") or []
            self.assertTrue(embedded, "%s 缺少内嵌示例" % filename)
            for example in embedded:
                self.assertIsNone(validator.validate(example, schema),
                                  "%s 的内嵌示例不合法" % filename)


class DamagedCopyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_missing_required_field_fails(self):
        health = json.loads((EXAMPLES / "health.json").read_text(encoding="utf-8"))
        del health["overall"]
        path = self.tmp / "health.json"
        path.write_text(json.dumps(health, ensure_ascii=False), encoding="utf-8")
        proc = run_validate(SCHEMAS["health"], path)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("overall", proc.stderr)

    def test_wrong_type_fails(self):
        online = json.loads((EXAMPLES / "online.json").read_text(encoding="utf-8"))
        online["platforms"] = "not-a-list"
        path = self.tmp / "online.json"
        path.write_text(json.dumps(online, ensure_ascii=False), encoding="utf-8")
        proc = run_validate(SCHEMAS["online"], path)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("platforms", proc.stderr)
        self.assertIn("类型", proc.stderr)

    def test_unknown_enum_fails(self):
        state = json.loads((EXAMPLES / "pack-state.json").read_text(encoding="utf-8"))
        state["version"] = 9
        path = self.tmp / "pack-state.json"
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        proc = run_validate(SCHEMAS["pack-state"], path)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("version", proc.stderr)

    def test_jsonl_line_error_reports_line_number(self):
        lines = (EXAMPLES / "usage-history.jsonl").read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[1])
        record["platforms"][0]["remaining"] = "many"
        lines[1] = json.dumps(record, ensure_ascii=False)
        path = self.tmp / "history.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        proc = run_validate(SCHEMAS["usage-history"], path)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("line 2", proc.stderr)

    def test_first_error_path_is_reported(self):
        online = json.loads((EXAMPLES / "online.json").read_text(encoding="utf-8"))
        online["platforms"][0]["status"] = "banana"
        path = self.tmp / "online.json"
        path.write_text(json.dumps(online, ensure_ascii=False), encoding="utf-8")
        proc = run_validate(SCHEMAS["online"], path)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("$.platforms[0].status", proc.stderr)


if __name__ == "__main__":
    unittest.main()

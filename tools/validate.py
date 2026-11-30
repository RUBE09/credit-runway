#!/usr/bin/env python3
"""stdlib 轻量 JSON Schema（子集）校验器。

用法：
  python tools/validate.py <schema.json> <file.json|file.jsonl>

支持的关键字（足够覆盖本仓 schema/ 下的四份契约）：
  type（可为数组）、enum、required、properties、additionalProperties
  （布尔或子 schema）、items。遇到未知关键字忽略（子集实现，非通用校验器）。

- .json 文件整体校验；.jsonl 文件逐行校验，错误带行号。
- 合规 exit 0；违规 exit 1，打印首个错误位置（JSON 路径）。
"""

import json
import sys
from pathlib import Path


def _tname(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _type_ok(value, expected):
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "null":
        return value is None
    return True


def validate(instance, schema, path="$"):
    """返回首个错误描述（字符串）或 None。"""
    types = schema.get("type")
    if types is not None:
        if isinstance(types, str):
            types = [types]
        if not any(_type_ok(instance, item) for item in types):
            return "%s: 类型应为 %s，实际是 %s" % (
                path, " / ".join(types), _tname(instance))
    if "enum" in schema and instance not in schema["enum"]:
        return "%s: 值 %s 不在枚举 %s 中" % (
            path, json.dumps(instance, ensure_ascii=False), schema["enum"])
    if isinstance(instance, dict):
        for key in schema.get("required") or []:
            if key not in instance:
                return "%s: 缺少必需字段 %s" % (path, key)
        properties = schema.get("properties") or {}
        for key, subschema in properties.items():
            if key in instance:
                error = validate(instance[key], subschema, "%s.%s" % (path, key))
                if error:
                    return error
        extra = schema.get("additionalProperties")
        if isinstance(extra, dict):
            for key, value in instance.items():
                if key not in properties:
                    error = validate(value, extra, "%s.%s" % (path, key))
                    if error:
                        return error
    if isinstance(instance, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for index, value in enumerate(instance):
                error = validate(value, items, "%s[%d]" % (path, index))
                if error:
                    return error
    return None


def validate_file(schema_path, data_path):
    schema = json.loads(Path(schema_path).read_text(encoding="utf-8"))
    data_path = Path(data_path)
    if data_path.suffix.lower() == ".jsonl":
        lines = data_path.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError as exc:
                return "line %d: JSON 解析失败（%s）" % (number, exc)
            error = validate(record, schema, "$")
            if error:
                return "line %d %s" % (number, error)
        return None
    try:
        document = json.loads(data_path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        return "JSON 解析失败（%s）" % exc
    return validate(document, schema, "$")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("用法：python tools/validate.py <schema.json> <file.json|file.jsonl>",
              file=sys.stderr)
        return 2
    schema_path, data_path = argv
    try:
        error = validate_file(schema_path, data_path)
    except OSError as exc:
        print("读取失败：%s" % exc, file=sys.stderr)
        return 1
    if error:
        print("INVALID %s -> %s" % (data_path, error), file=sys.stderr)
        return 1
    print("OK %s" % data_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

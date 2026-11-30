#!/usr/bin/env python3
"""把一份 monitoring\\reports 快照导入为脱敏示例数据集（examples/）。

用法：
  python tools/import_data.py --reports C:\\path\\to\\monitoring\\reports [--out examples]

输入（均为快照 JSON/JSONL）：
  .health.json / .online.json / .usage-history.jsonl / .pack-state.json
输出：
  <out>/health.json / online.json / usage-history.jsonl / pack-state.json

脱敏规则：
- .health.json 里的本机绝对路径 -> 中性占位 C:\\stack-root；
- 每条日志最后 100 行（与报告“离线诊断”同口径）内联到 logs[].Tail，写入前清洗：
  Windows 用户目录路径、用户<数字>、15-17 位连续数字（设备/账号 ID 掩码为 REDACTED）；
- .pack-state.json 的 codebuddy-* 包 ID 按排序合成化为 pack-0001 起（幂等映射）；
- .online.json 重写：按快照时刻从 .pack-state.json 计算“未过期队列”的
  used_unexpired / total_unexpired（含已用完未过期的包）；无包级数据的平台显式 null；
- 写盘后再做一次隐私扫描（用户目录 / 邮箱 / 15-17 位数字串 / 机器名前缀），命中即失败。

幂等：同一输入重复运行，输出字节一致。本工具不联网、不读取任何凭据。
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLACEHOLDER_ROOT = r"C:\stack-root"
TAIL_LINES = 100

INPUTS = (".health.json", ".online.json", ".usage-history.jsonl", ".pack-state.json")

_WIN_USERS_PATH = re.compile(r"[A-Za-z]:\\+Users\\+[^\s\"']+")
_WIN_ABS = re.compile(r"^[A-Za-z]:[\\/]")
_USER_ID = re.compile(r"用户\d+")
_LONG_ID = re.compile(r"\d{15,17}")
_CODEBUDDY = re.compile(r"^codebuddy-")

PRIVACY = (
    ("用户目录路径", re.compile(r"[A-Za-z]:\\+Users\\+", re.I)),
    ("邮箱", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("15-17 位数字串", re.compile(r"\d{15,17}")),
    ("机器名前缀", re.compile(r"LAPTOP[-_]", re.I)),
)


def scrub_text(value):
    """清洗任意字符串：整串绝对路径 -> 占位；内嵌用户目录 / 用户 ID / 长数字 ID 掩码。"""
    if _WIN_ABS.match(value):
        return PLACEHOLDER_ROOT
    value = _WIN_USERS_PATH.sub(lambda match: PLACEHOLDER_ROOT, value)
    value = _USER_ID.sub("用户REDACTED", value)
    value = _LONG_ID.sub("REDACTED", value)
    return value


def scrub_json(value):
    if isinstance(value, dict):
        return {key: scrub_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [scrub_json(item) for item in value]
    if isinstance(value, str):
        return scrub_text(value)
    return value


def read_log_tail(stack_root, rel):
    if not rel:
        return None
    path = Path(rel)
    if not path.is_absolute():
        path = stack_root / path
    try:
        if not path.is_file():
            return None
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = raw.splitlines()[-TAIL_LINES:]
    return [scrub_text(line) for line in lines]


def build_health(reports, stack_root):
    health = json.loads((reports / ".health.json").read_text(encoding="utf-8-sig"))
    health = scrub_json(health)
    inlined = 0
    for row in health.get("logs") or []:
        tail = read_log_tail(stack_root, row.get("Path"))
        if tail is not None:
            row["Tail"] = "\n".join(tail)
            inlined += 1
    return health, inlined


def build_pack_state(reports):
    state = json.loads((reports / ".pack-state.json").read_text(encoding="utf-8-sig"))
    state = scrub_json(state)
    ids = set()
    for platform in (state.get("platforms") or {}).values():
        for pack_id in (platform.get("packs") or {}):
            if _CODEBUDDY.match(str(pack_id)):
                ids.add(str(pack_id))
    mapping = {old: "pack-%04d" % (index + 1)
               for index, old in enumerate(sorted(ids))}
    if mapping:
        for platform in (state.get("platforms") or {}).values():
            packs = platform.get("packs")
            if isinstance(packs, dict) and any(key in mapping for key in packs):
                platform["packs"] = {mapping.get(key, key): value
                                     for key, value in packs.items()}
    return state, len(mapping)


def _parse_minute(value):
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None


def _cohort_fields(platform_state, reference):
    """未过期队列（含已用完未过期）的 (used, total)，以快照时刻为界。"""
    if not isinstance(platform_state, dict):
        return None, None
    used = 0.0
    total = 0.0
    for pack in (platform_state.get("packs") or {}).values():
        expiry = _parse_minute(pack.get("expire_at"))
        if expiry is not None and expiry <= reference:
            continue
        pack_used = float(pack.get("used") or 0)
        used += pack_used
        total += pack_used + float(pack.get("remaining") or 0)
    return round(used, 2), round(total, 2)


def inject_cohort(online, state):
    """给 online 行补 used_unexpired / total_unexpired（无包级数据的平台显式 null）。"""
    try:
        reference = datetime.fromisoformat(
            str(online.get("generated_at")).replace("Z", "+00:00")).replace(tzinfo=None)
    except (TypeError, ValueError):
        return online
    platforms = state.get("platforms") or {}
    for row in online.get("platforms") or []:
        used, total = _cohort_fields(platforms.get(row.get("platform")), reference)
        row["used_unexpired"] = used
        row["total_unexpired"] = total
    return online


def scan_outputs(out_dir):
    hits = []
    for path in sorted(out_dir.glob("*")):
        if not path.is_file() or path.suffix.lower() not in (".json", ".jsonl"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for label, pattern in PRIVACY:
            for match in pattern.finditer(text):
                start = max(0, match.start() - 30)
                hits.append((path.name, label, text[start:match.end() + 30]))
    return hits


def main(argv=None):
    parser = argparse.ArgumentParser(description="导入 monitoring/reports 快照为脱敏示例数据")
    parser.add_argument("--reports", required=True, help="monitoring\\reports 目录")
    parser.add_argument("--out", default=str(ROOT / "examples"), help="输出目录（默认 examples/）")
    args = parser.parse_args(argv)

    reports = Path(args.reports)
    out_dir = Path(args.out)
    missing = [name for name in INPUTS if not (reports / name).is_file()]
    if missing:
        raise SystemExit("缺少快照文件：%s" % "、".join(missing))
    out_dir.mkdir(parents=True, exist_ok=True)
    stack_root = reports.parent.parent

    health, inlined = build_health(reports, stack_root)
    (out_dir / "health.json").write_text(
        json.dumps(health, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print("health.json       <- .health.json（root/路径 -> %s；内联 %d 条日志末尾 %d 行）"
          % (PLACEHOLDER_ROOT, inlined, TAIL_LINES))

    data = (reports / ".usage-history.jsonl").read_bytes()
    (out_dir / "usage-history.jsonl").write_bytes(data)
    print("usage-history.jsonl <- .usage-history.jsonl（原样复制，%d 字节）" % len(data))

    state, mapped = build_pack_state(reports)
    online = json.loads((reports / ".online.json").read_text(encoding="utf-8-sig"))
    online = scrub_json(online)
    online = inject_cohort(online, state)
    (out_dir / "online.json").write_text(
        json.dumps(online, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print("online.json       <- .online.json（重写：注入未过期队列 used_unexpired/total_unexpired）")

    (out_dir / "pack-state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8", newline="\n")
    print("pack-state.json   <- .pack-state.json（合成 %d 个 codebuddy-* 包 ID）" % mapped)

    hits = scan_outputs(out_dir)
    if hits:
        for name, label, snippet in hits:
            print("隐私命中 [%s] %s：%s" % (label, name, snippet.replace("\n", " ")))
        raise SystemExit("输出目录未通过隐私扫描，已停止")
    print("隐私扫描：0 命中")
    return 0


if __name__ == "__main__":
    sys.exit(main())

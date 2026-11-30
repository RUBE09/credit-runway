"""stack.json 的唯一读取入口：平台、任务、路径与阈值。

改默认值只改仓库根目录的 stack.json；个人差异写到同目录 stack.local.json
（已 gitignore）。合并规则（Python / PowerShell 两侧一致）：
- 顶层标量与嵌套对象：local 覆盖，thresholds / paths 等对象递归合并；
- tasks 按 name、platforms 按 id 逐元素合并（命中则字段合并，local 优先，未提及的
  元素与字段原样保留；local 新增的元素追加在末尾）；
- 数组（如 times、expiry_windows_days）整体替换。

render_html / tools/sync-config.py 都走这里；PowerShell 侧用
monitoring/stack-config.ps1 读同一份合并视图。
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "stack.json"
LOCAL_NAME = "stack.local.json"

_cache = {}


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _deep_merge(base, local):
    """dict 递归合并，local 优先；列表与标量整体替换。"""
    if isinstance(base, dict) and isinstance(local, dict):
        merged = dict(base)
        for key, value in local.items():
            merged[key] = _deep_merge(merged[key], value) if key in merged else value
        return merged
    return local


def _merge_items(base_items, local_items, key):
    """列表按 key 逐元素合并：命中则字段合并，否则追加（保持 base 顺序）。"""
    merged = [dict(item) for item in base_items]
    positions = {item[key]: pos for pos, item in enumerate(merged)}
    for item in local_items:
        if not isinstance(item, dict) or key not in item:
            raise ValueError("stack.local.json 的列表元素缺少 %s 键：%r" % (key, item))
        if item[key] in positions:
            pos = positions[item[key]]
            merged[pos] = _deep_merge(merged[pos], item)
        else:
            positions[item[key]] = len(merged)
            merged.append(dict(item))
    return merged


def _merge_config(base, local):
    merged = _deep_merge(
        base, {k: v for k, v in local.items() if k not in ("tasks", "platforms")})
    if "tasks" in local:
        merged["tasks"] = _merge_items(base.get("tasks", []), local["tasks"], "name")
    if "platforms" in local:
        merged["platforms"] = _merge_items(base.get("platforms", []), local["platforms"], "id")
    return merged


def _resolve_paths(base, local):
    """base 缺省为仓库根 stack.json，此时自动发现同目录 stack.local.json；
    显式传入的 base 不自动发现（测试/工具场景不受本机 local 影响）。"""
    if base is None:
        base_path = CONFIG_PATH
        discover = True
    else:
        base_path = Path(base)
        discover = base_path.resolve() == CONFIG_PATH.resolve()
    if local is not None:
        local_path = Path(local)
    elif discover:
        candidate = CONFIG_PATH.parent / LOCAL_NAME
        local_path = candidate if candidate.is_file() else None
    else:
        local_path = None
    return base_path, local_path


def load(base=None, local=None):
    """读取并缓存合并视图；不同 base/local 组合分别缓存，便于测试。"""
    base_path, local_path = _resolve_paths(base, local)
    key = (str(base_path), str(local_path) if local_path else None)
    if key not in _cache:
        data = _read_json(base_path)
        if local_path is not None:
            data = _merge_config(data, _read_json(local_path))
        if not isinstance(data.get("platforms"), list) or not isinstance(data.get("tasks"), list):
            raise ValueError("stack.json 缺少 platforms / tasks")
        _cache[key] = data
    return _cache[key]


def platforms(path=None):
    return load(path)["platforms"]


def tasks(path=None):
    return load(path)["tasks"]


def platform_names(path=None):
    return [item["name"] for item in platforms(path)]


def platform_by_name(name, path=None):
    for item in platforms(path):
        if item["name"] == name:
            return item
    raise KeyError("stack.json 里没有平台：%s" % name)


def tasks_for_platform(platform_id, path=None):
    return [item for item in tasks(path) if item.get("platform") == platform_id]


def token_days(platform_name, path=None):
    """凭证告警阈值：urgent 为"即将过期"，warn 为"不足 N 天"。"""
    data = load(path).get("thresholds", {}).get("token_days", {})
    return data.get(platform_name) or {}

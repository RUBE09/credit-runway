"""周报摘要：把当前健康快照 + 近 7/30 天消耗写成 reports/weekly-YYYY-WW.md。

只在详细报告生成时写一次，覆盖同一周的旧文件；不新增计划任务。
"""

import math
from datetime import datetime
from pathlib import Path

import stack_config


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(value):
    number = _num(value)
    if number is None:
        return "—"
    if abs(number) >= 100 or float(number).is_integer():
        return "{:,.0f}".format(number)
    return "{:,.2f}".format(number).rstrip("0").rstrip(".")


def _days(value):
    number = _num(value)
    return "—" if number is None else ("%.1f 天" % number)


def _nearest_expiry(online):
    best = None
    for pack in online.get("packs") or []:
        remaining = _num(pack.get("remaining")) or 0
        expire_at = str(pack.get("expire_at") or "")
        if remaining <= 0 or not expire_at:
            continue
        if best is None or expire_at < best:
            best = expire_at
    if not best:
        return "—"
    try:
        left = (datetime.strptime(best[:10], "%Y-%m-%d").date() - datetime.now().date()).days
        return "%s（%d 天）" % (best[5:10], max(0, left))
    except ValueError:
        return best[5:10]


def build(health, week_day=None):
    """返回 (文件名, markdown 文本)。week_day 默认取报告的生成日期。"""
    stamp = health.get("generated_at") or ""
    try:
        moment = datetime.fromisoformat(str(stamp))
    except ValueError:
        moment = datetime.now()
    if week_day is not None:
        moment = week_day
    iso = moment.isocalendar()
    name = "weekly-%d-W%02d.md" % (iso[0], iso[1])

    online_rows = {row.get("platform"): row for row in health.get("_online") or []}
    runway_rows = {row.get("platform"): row
                   for row in (health.get("_runway") or {}).get("platforms") or []}
    daily = health.get("_usage_daily") or {}
    by_platform = daily.get("by_platform") or {}
    period = health.get("_period_stats") or {}

    balances = []
    for name_ in stack_config.platform_names():
        row = online_rows.get(name_) or {}
        if row.get("status") == "ok":
            balances.append(_num(row.get("remaining")) or 0.0)
    total_balance = sum(balances)

    def period_line(window):
        row = period.get(window) or {}
        current = _num(row.get("current"))
        previous = _num(row.get("previous"))
        if current is None:
            return "无实测样本"
        text = _fmt(current)
        if previous is None:
            return text + "（上期无样本）"
        if previous <= 0:
            return "%s（上期 %s）" % (text, _fmt(previous))
        return "%s（上期 %s，%+.0f%%）" % (text, _fmt(previous),
                                         (current - previous) / previous * 100)

    lines = [
        "# 签到栈周报 %d-W%02d" % (iso[0], iso[1]),
        "",
        "- 生成：%s" % (stamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        "- 总余额：%s（五个平台原始积分合计，只作数量级参考）" % _fmt(total_balance),
        "- 近 7 天消耗：%s" % period_line(7),
        "- 近 30 天消耗：%s" % period_line(30),
        "- 30 天覆盖：%d / 30 天实测" % int(daily.get("measured_days") or 0),
        "",
        "## 分平台",
        "",
        "| 平台 | 余额 | 近 7 天消耗 | 最近到期 | 有效跑道 |",
        "|---|---|---|---|---|",
    ]
    for name_ in stack_config.platform_names():
        online = online_rows.get(name_) or {}
        if online.get("status") != "ok":
            lines.append("| %s | — | — | — | — |" % name_)
            continue
        series = by_platform.get(name_) or []
        used7 = sum(series[-7:]) if series else 0.0
        runway = runway_rows.get(name_) or {}
        lines.append("| %s | %s | %s | %s | %s |" % (
            name_, _fmt(online.get("remaining")), _fmt(used7),
            _nearest_expiry(online), _days(runway.get("effective_runway"))))

    issues = []
    for row in health.get("checks") or []:
        if str(row.get("Status") or "").upper() in ("WARN", "FAIL"):
            issues.append("- [%s] %s：%s" % (row.get("Status"), row.get("Item"),
                                            row.get("Detail") or ""))
    lines += ["", "## 需关注", ""]
    lines += issues or ["- 无（WARN/FAIL 均未命中）"]
    lines.append("")
    return name, "\n".join(lines)


def write(health, reports_dir, week_day=None):
    name, text = build(health, week_day=week_day)
    path = Path(reports_dir) / name
    path.write_text(text, encoding="utf-8")
    return path

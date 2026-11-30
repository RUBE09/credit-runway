#!/usr/bin/env python3
"""Render the on-demand detailed HTML health dashboard."""

import argparse
import html
import json
import math
from datetime import datetime
from pathlib import Path

import credit_value
import runway
import stack_config
import usage_history

# 平台清单来自仓库根目录的 stack.json（单一来源）；顺序即卡片顺序。
PLATFORMS = [
    {"name": item["name"], "task": item["primary_task"], "token": item["token"],
     "log": item["log"], "online": item["online"], "accent": item["accent"]}
    for item in stack_config.platforms()
]

STATUS_TEXT = {"OK": "正常", "INFO": "信息", "WARN": "注意", "FAIL": "异常"}
STATUS_CLASS = {"OK": "ok", "INFO": "info", "WARN": "warn", "FAIL": "bad"}
RANK = {"OK": 0, "INFO": 0, "WARN": 1, "FAIL": 2}
RUNWAY_AXIS_DAYS = 35


def worst(*statuses):
    best = "OK"
    for status in statuses:
        if RANK.get(status, 0) > RANK.get(best, 0):
            best = status
    return best


def esc(value):
    return html.escape("" if value is None else str(value))


def badge(status, label=None):
    status = status if status in STATUS_TEXT else "INFO"
    return '<span class="badge %s">%s</span>' % (
        STATUS_CLASS[status], esc(label or STATUS_TEXT[status]))


def fmt_num(value, unit=""):
    if value is None:
        return "—"
    try:
        value = float(value)
        if abs(value - round(value)) < 1e-9:
            text = "{:,}".format(int(round(value)))
        else:
            text = ("{:,.2f}".format(value)).rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        text = str(value)
    return text + ((" " + unit) if unit else "")


def nearest_expiry_note(nearest):
    """卡片临期提示的文案：0 天算"今天"，其余"还有 N 天"。"""
    if nearest is None:
        return ""
    amount = fmt_num(nearest["remaining"])
    if nearest["days"] <= 0:
        return "今天过期 %s 积分" % amount
    return "还有 %d 天过期 %s 积分" % (nearest["days"], amount)


def window_sum(packs, days):
    total = 0.0
    for pack in packs or []:
        if not pack.get("count_for_expiry", True):
            continue
        value = pack.get("days_left")
        if value is None:
            continue
        try:
            value = float(value)
            if 0 <= value <= days:
                total += float(pack.get("remaining") or 0)
        except (TypeError, ValueError):
            continue
    return round(total, 2)


def nearest_expiry(packs):
    """Return the earliest expiry day and the total remaining expiring that day."""
    groups = {}
    for pack in packs or []:
        if not pack.get("count_for_expiry", True):
            continue
        try:
            remaining = float(pack.get("remaining") or 0)
            days = float(pack.get("days_left"))
        except (TypeError, ValueError):
            continue
        if remaining <= 0 or days < 0:
            continue
        expire_at = str(pack.get("expire_at") or "")
        key = expire_at[:10] or "days:%s" % days
        group = groups.get(key)
        if group is None:
            group = {"days": days, "remaining": 0.0, "expire_at": expire_at}
            groups[key] = group
        group["days"] = min(group["days"], days)
        group["remaining"] += remaining
    if not groups:
        return None
    best = min(groups.values(), key=lambda item: (item["days"], item["expire_at"]))
    return {
        "days": max(0, math.ceil(best["days"])),
        "remaining": round(best["remaining"], 2),
    }


def nearest_cycle(packs, days=7):
    """Earliest cycle quota resetting within the warning window."""
    best = None
    for pack in packs or []:
        if pack.get("count_for_expiry", True):
            continue
        try:
            remaining = float(pack.get("remaining") or 0)
            left = float(pack.get("days_left"))
        except (TypeError, ValueError):
            continue
        if remaining <= 0 or left < 0 or left > days:
            continue
        expire_at = str(pack.get("expire_at") or "")
        if best is None or left < best["left"]:
            best = {"remaining": round(remaining, 2), "left": left, "expire_at": expire_at}
    return best


def fmt_hours(value):
    if value is None:
        return ""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return "0 分钟"
    if value < 1:
        return "%d 分钟" % max(1, round(value * 60))
    if value < 48:
        return "%.1f 小时" % value
    return "%.1f 天" % (value / 24)


def fmt_days(value):
    if value is None:
        return "—"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "—"
    if value >= 999:
        return ">999 天"
    if value >= 10:
        return "%.0f 天" % value
    return "%.1f 天" % value


def nice_max(value):
    value = float(value or 0)
    if value <= 0:
        return 1.0
    exponent = math.floor(math.log10(value))
    base = 10 ** exponent
    for step in (1, 2, 5, 10):
        if value <= step * base:
            return float(step * base)
    return float(10 * base)


def nice_axis(low, high, ticks=5):
    """Snap an axis to round numbers.

    Returns (axis_low, axis_high, tick_values) so every label is a readable
    multiple of the step instead of an arbitrary slice of the data range.
    """
    low = float(low)
    high = float(high)
    if high <= low:
        high = low + 1.0
    raw = (high - low) / max(1, ticks - 1)
    magnitude = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1.0
    step = magnitude * 10
    for multiplier in (1, 2, 2.5, 5, 10):
        if magnitude * multiplier >= raw:
            step = magnitude * multiplier
            break
    axis_low = math.floor(low / step) * step
    axis_high = math.ceil(high / step) * step
    values = []
    current = axis_low
    while current <= axis_high + step * 0.5:
        values.append(round(current, 6))
        current += step
    return axis_low, axis_high, values


def fmt_axis(value):
    value = float(value)
    if abs(value) >= 1e9:
        return "%.1fB" % (value / 1e9)
    if abs(value) >= 1e6:
        return "%.1fM" % (value / 1e6)
    if abs(value) >= 1e3:
        return "%.1fK" % (value / 1e3)
    return fmt_num(value)


def stacked_bar_svg(daily):
    days = daily.get("days") or []
    totals = daily.get("totals") or []
    by_platform = daily.get("by_platform") or {}
    estimated_by = daily.get("estimated_by_platform") or {}
    if not days:
        return '<div class="chart-empty">暂无每日消耗样本</div>'
    width, height = 760, 280
    left, right, top, bottom = 48, 12, 16, 38
    plot_w, plot_h = width - left - right, height - top - bottom
    count = len(days)
    step = plot_w / count
    bar_w = max(2.0, step * 0.62)
    _, ymax, axis_ticks = nice_axis(0, max(totals) if totals else 0, 5)
    parts = []
    for value in axis_ticks:
        y = top + plot_h * (1 - value / ymax) if ymax else top + plot_h
        parts.append(
            '<line x1="%s" y1="%.1f" x2="%s" y2="%.1f" '
            'stroke="var(--line-hair-2)" stroke-width="1"/>'
            % (left, y, width - right, y))
        parts.append(
            '<text x="%s" y="%.1f" fill="var(--muted)" font-size="10.5" '
            'text-anchor="end">%s</text>'
            % (left - 8, y + 3, esc(fmt_axis(value))))
    for index, day in enumerate(days):
        bottom_value = 0.0
        for platform in PLATFORMS:
            name = platform["online"]
            values = by_platform.get(name) or []
            estimated = estimated_by.get(name) or []
            value = values[index] if index < len(values) else 0
            estimate = estimated[index] if index < len(estimated) else 0
            if value <= 0:
                continue
            estimate = min(float(value), max(0.0, float(estimate)))
            measured_value = float(value) - estimate
            if estimate > 0:
                estimate_h = estimate / ymax * plot_h
                x = left + index * step + (step - bar_w) / 2
                y = top + plot_h - bottom_value - estimate_h
                parts.append(
                    '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="1.5" '
                    'fill="%s" opacity=".28"><title>%s · %s：%s（估算回填）</title>'
                    '</rect>'
                    % (x, y, bar_w, estimate_h, platform["accent"],
                       esc(day), esc(name), esc(fmt_num(estimate))))
                bottom_value += estimate_h
            if measured_value > 0:
                measured_h = measured_value / ymax * plot_h
                x = left + index * step + (step - bar_w) / 2
                y = top + plot_h - bottom_value - measured_h
                parts.append(
                    '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="1.5" '
                    'fill="%s" opacity=".9"><title>%s · %s：%s（实测）</title>'
                    '</rect>'
                    % (x, y, bar_w, measured_h, platform["accent"],
                       esc(day), esc(name), esc(fmt_num(measured_value))))
                bottom_value += measured_h
        if index % 5 == 0 or index == count - 1:
            x = left + index * step + step / 2
            parts.append(
                '<text x="%.1f" y="%d" fill="var(--muted)" font-size="10.5" '
                'text-anchor="middle">%s</text>'
                % (x, height - 12, esc(day[5:])))
    svg = ('<svg viewBox="0 0 %d %d" role="img" aria-label="每日消耗按平台堆叠">'
           '%s</svg>') % (width, height, "".join(parts))
    return svg


def balance_line_svg(daily):
    days = daily.get("days") or []
    balance = daily.get("balance") or []
    points = [(index, float(value)) for index, value in enumerate(balance)
              if value is not None]
    if not days or not points:
        return '<div class="chart-empty">暂无余额快照</div>'
    width, height = 760, 280
    left, right, top, bottom = 48, 12, 16, 38
    plot_w, plot_h = width - left - right, height - top - bottom
    count = len(days)
    lows = [value for _, value in points]
    ymin, ymax = min(lows), max(lows)
    if ymax <= ymin:
        pad = max(1.0, abs(ymax) * 0.05)
    else:
        pad = (ymax - ymin) * 0.08
    low, high, axis_ticks = nice_axis(max(0.0, ymin - pad), ymax + pad, 5)

    def x_at(index):
        return left + (index * plot_w / (count - 1) if count > 1 else plot_w / 2)

    def y_at(value):
        return top + plot_h * (1 - (value - low) / (high - low))

    parts = []
    for value in axis_ticks:
        y = top + plot_h * (1 - (value - low) / (high - low))
        parts.append(
            '<line x1="%s" y1="%.1f" x2="%s" y2="%.1f" '
            'stroke="var(--line-hair-2)" stroke-width="1"/>'
            % (left, y, width - right, y))
        parts.append(
            '<text x="%s" y="%.1f" fill="var(--muted)" font-size="10.5" '
            'text-anchor="end">%s</text>'
            % (left - 8, y + 3, esc(fmt_axis(value))))
    if len(points) > 1:
        path = " ".join("%.1f,%.1f" % (x_at(index), y_at(value))
                        for index, value in points)
        parts.append(
            '<polyline points="%s" fill="none" stroke="var(--blue)" '
            'stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/>'
            % path)
    for index, value in points:
        parts.append(
            '<circle cx="%.1f" cy="%.1f" r="3.2" fill="var(--blue)" '
            'stroke="var(--chart-dot-ring)" stroke-width="1.5">'
            '<title>%s：%s</title></circle>'
            % (x_at(index), y_at(value), esc(days[index]), esc(fmt_num(value))))
    for index, day in enumerate(days):
        if index % 5 == 0 or index == count - 1:
            parts.append(
                '<text x="%.1f" y="%d" fill="var(--muted)" font-size="10.5" '
                'text-anchor="middle">%s</text>'
                % (x_at(index), height - 12, esc(day[5:])))
    return ('<svg viewBox="0 0 %d %d" role="img" aria-label="总余额走势">%s</svg>'
            % (width, height, "".join(parts)))


def trim_daily_series(daily):
    days = daily.get("days") or []
    totals = daily.get("totals") or []
    estimated_by = daily.get("estimated_by_platform") or {}
    first = 0
    while first < len(days):
        has_value = (totals[first] if first < len(totals) else 0) > 0
        if not has_value:
            has_value = any((values[first] if first < len(values) else 0) > 0
                            for values in estimated_by.values())
        if has_value:
            break
        first += 1
    if first == 0 or first >= len(days):
        return daily, days[0] if days else ""
    trimmed = dict(daily)
    for key in ("days", "totals", "estimated_totals", "measured",
                "estimated_days", "balance"):
        trimmed[key] = (daily.get(key) or [])[first:]
    for key in ("by_platform", "estimated_by_platform"):
        trimmed[key] = {
            name: values[first:] if isinstance(values, list) else values
            for name, values in (daily.get(key) or {}).items()
        }
    return trimmed, days[first]


def fmt_signed(value):
    if value is None:
        return None
    number = float(value)
    if abs(number) < 1e-9:
        return "0"
    return ("+" if number > 0 else "-") + fmt_num(abs(number))


def credit_change_block(health, entries, title, subtitle, foot, empty_text, show_coverage=False):
    measured = sum(1 for entry in entries if entry["measured"])
    if not measured:
        return ('<div class="today-usage"><div class="today-head"><div>'
                '<div class="today-title">%s</div>'
                '<div class="today-sub">%s</div>'
                '</div></div></div>' % (esc(title), esc(empty_text)))

    earned_total = sum(entry["earned"] for entry in entries if entry["measured"])
    used_total = sum(entry["used"] for entry in entries if entry["measured"])
    net_total = earned_total - used_total
    max_abs_net = max((abs(entry["net"]) for entry in entries if entry["measured"]),
                      default=0.0) or 1.0

    rows = []
    for entry in entries:
        platform = entry["platform"]
        dot = ('<i class="today-dot" style="background:%s;box-shadow:0 0 0 3px %s22"></i>'
               % (platform["accent"], platform["accent"]))
        if show_coverage and entry["measured"]:
            name = ('<span class="today-name today-name-stacked">'
                    '<span class="today-name-main">%s<span>%s</span></span>'
                    '<small>%s</small></span>'
                    % (dot, esc(platform["name"]), esc(entry.get("cover") or "")))
        else:
            name = ('<span class="today-name">%s<span>%s</span></span>'
                    % (dot, esc(platform["name"])))
        if not entry["measured"]:
            bar = '<span class="today-bar"></span>'
            cells = ('<span class="today-empty">—</span>'
                     '<span class="today-empty">—</span>'
                     '<span class="today-empty">—</span>')
        else:
            net = entry["net"]
            net_text = fmt_signed(net)
            net_class = ("today-pos" if net > 0 else
                         ("today-neg" if net < 0 else "today-empty"))
            fill = ""
            width = abs(net) / max_abs_net * 50.0
            if width >= 0.4:
                if net > 0:
                    fill = ('<i class="today-bar-fill is-pos" '
                            'style="left:50%%;width:%.2f%%"></i>' % width)
                else:
                    fill = ('<i class="today-bar-fill is-neg" '
                            'style="right:50%%;width:%.2f%%"></i>' % width)
            bar = ('<span class="today-bar"><i class="today-bar-zero"></i>%s</span>'
                   % fill)
            # 对账：净变化应等于余额实际变化；不等就在悬停里提示差多少
            balance = entry.get("balance")
            tip = ""
            if balance is not None and abs(balance - net) >= 1:
                tip = ' title="余额实际变化 %s，与净变化相差 %s"' % (
                    fmt_signed(balance), fmt_num(abs(balance - net)))
            cells = ('<span class="today-pos">%s</span>'
                     '<span>%s</span>'
                     '<span class="today-pill %s"%s>%s</span>'
                     % (esc(fmt_signed(entry["earned"])), esc(fmt_num(entry["used"])),
                        net_class, tip, esc(net_text)))
        rows.append(
            '<div class="today-row">%s%s<span class="today-metrics">%s</span></div>'
            % (name, bar, cells))

    net_text = fmt_signed(net_total)
    net_class = ("today-pos" if net_total > 0 else
                 ("today-neg" if net_total < 0 else "today-empty"))
    total_row = (
        '<div class="today-row today-row-total"><span class="today-name">合计</span>'
        '<span class="today-bar"></span><span class="today-metrics">'
        '<span class="today-pos">%s</span><span>%s</span>'
        '<span class="today-pill %s">%s</span></span></div>'
        % (esc(fmt_signed(earned_total)), esc(fmt_num(used_total)),
           net_class, esc(net_text)))

    # 余额对账：各平台"余额实际变化"之和 vs 表中净变化合计。差额只可能来自
    # 旧口径未测区间（used 回落且余额上升）、积分过期或同期发放未被识别。
    reconcile = ""
    balances = [entry["balance"] for entry in entries
                if entry["measured"] and entry.get("balance") is not None]
    estimated = sum(entry.get("estimated") or 0 for entry in entries if entry["measured"])
    if balances:
        balance_total = sum(balances)
        gap = abs(balance_total - net_total)
        if gap >= 1:
            reconcile = "；余额实际变化 %s，与净变化相差 %s%s" % (
                fmt_signed(balance_total), fmt_num(gap),
                "（%d 段按余额差估算；旧口径未测区间、积分过期或同期发放会计入差额）" % estimated
                if estimated else "（旧口径未测区间、积分过期或同期发放）")
        elif estimated:
            reconcile = "（%d 段按余额差估算，与余额变化对账一致）" % estimated

    stamp = ""
    try:
        moment = datetime.fromisoformat(
            str(health.get("generated_at") or "").replace("Z", "+00:00"))
        stamp = "，%s 采样" % moment.strftime("%H:%M")
    except (ValueError, TypeError):
        pass
    return (
        '<div class="today-usage">'
        '<div class="today-head"><div class="today-heading">'
        '<div class="today-title">%s</div>'
        '<div class="today-sub">%s</div></div></div>'
        '<div class="today-table">'
        '<div class="today-row today-row-head"><span class="today-name">平台</span>'
        '<span class="today-bar"></span><span class="today-metrics">'
        '<span>获取</span><span>使用</span><span>净变化</span></span></div>'
        '%s%s</div>'
        '<div class="today-foot">%s%s</div>'
        '</div>'
        % (esc(title), esc(subtitle),
           "".join(rows), total_row, esc(foot + reconcile), esc(stamp)))


def today_usage_block(health):
    stats = health.get("_usage_stats") or {}
    entries = []
    for platform in PLATFORMS:
        row = stats.get(platform["online"]) or {}
        used = row.get("today")
        entry = {"platform": platform, "measured": used is not None,
                 "balance": row.get("today_balance_delta"),
                 "estimated": row.get("today_estimated") or 0}
        if used is not None:
            used = float(used)
            earned = float(row.get("today_earned") or 0.0)
            entry.update(used=used, earned=earned, net=earned - used)
        entries.append(entry)
    return credit_change_block(
        health, entries, "今日积分变化",
        "获取 / 使用 / 净变化 · 00:00 后快照差分，跨零点样本含前一日尾段",
        "原始积分 · 五平台单位不同，合计只作数量级参考",
        "今日尚无实测样本，至少两次采样后显示。")


def recent_usage_block(health, days=3):
    stats = health.get("_window_stats") or {}
    entries = []
    for platform in PLATFORMS:
        row = stats.get(platform["online"]) or {}
        measured = row.get("earned") is not None
        entry = {"platform": platform, "measured": measured,
                 "cover": "%d/%d 天" % (row.get("measured_days") or 0, days),
                 "balance": row.get("balance_delta"),
                 "estimated": row.get("estimated") or 0}
        if measured:
            entry.update(earned=float(row["earned"]), used=float(row["used"]),
                         net=float(row["net"]))
        entries.append(entry)
    return credit_change_block(
        health, entries, "近三日积分变化",
        "获取 / 使用 / 净变化 · 按快照结束日归属，含今日",
        "原始积分 · 近三日合计，每行标注有效天数；合计只作数量级参考",
        "近三日暂无实测样本。", show_coverage=True)


def _compare_text(period_stats, window):
    """本期 vs 上期消耗的一句话说明（用于趋势卡片的副标题）。"""
    row = (period_stats or {}).get(window) or {}
    current = row.get("current")
    previous = row.get("previous")
    if current is None:
        return "本期无实测样本"
    if previous is None:
        return "上期无实测样本"
    if previous <= 0:
        return "上期 %s" % fmt_num(previous)
    pct = (current - previous) / previous * 100.0
    return "上期 %s（%+.0f%%）" % (fmt_num(previous), pct)


def platform_balance_grid(daily):
    """分平台余额小折线：每个平台按自己的量程，避免被大盘数值压平。"""
    series = daily.get("balance_by_platform") or {}
    if not series:
        return ""
    cells = []
    for platform in PLATFORMS:
        values = series.get(platform["name"]) or []
        points = [(index, float(value)) for index, value in enumerate(values)
                  if value is not None]
        if len(points) < 2:
            continue
        width, height = 220, 46
        low = min(value for _, value in points)
        high = max(value for _, value in points)
        span = (high - low) or max(1.0, abs(high) * 0.1)
        step = width / float(max(1, len(values) - 1))
        xy = [(index * step, height - 4 - (value - low) / span * (height - 10))
              for index, value in points]
        path = " ".join("%.1f,%.1f" % point for point in xy)
        last_x, last_y = xy[-1]
        first_value = points[0][1]
        last_value = points[-1][1]
        delta = last_value - first_value
        tone = "var(--ok)" if delta >= 0 else "var(--bad)"
        delta_text = "%s%s" % ("+" if delta > 0 else "", fmt_num(delta))
        if first_value > 0:
            delta_text += "（%+.0f%%）" % (delta / first_value * 100.0)
        cells.append(
            '<div class="pbal" style="--accent:%s" data-platform="%s">'
            '<div class="pbal-head"><span class="pbal-dot"></span>'
            '<span class="pbal-name">%s</span><b>%s</b></div>'
            '<svg viewBox="0 0 %d %d" role="img" aria-label="%s 余额走势">'
            '<polyline points="%s" fill="none" stroke="%s" stroke-width="1.6" '
            'stroke-linejoin="round" stroke-linecap="round"/>'
            '<circle cx="%.1f" cy="%.1f" r="2.2" fill="%s"/></svg>'
            '<div class="pbal-foot">30 天 <span style="color:%s">%s</span></div>'
            '</div>' % (
                platform["accent"], esc(platform["name"]), esc(platform["name"]),
                esc(fmt_num(last_value)),
                width, height, esc(platform["name"]), path,
                platform["accent"], last_x, last_y, platform["accent"],
                tone, esc(delta_text)))
    if not cells:
        return ""
    return '<div class="pbal-grid">%s</div>' % "".join(cells)


def trend_section(health):
    daily = health.get("_usage_daily") or {}
    measured = int(daily.get("measured_days") or 0)
    if not daily or measured == 0:
        return ('<div class="panel"><div class="note">尚无趋势样本；至少两次运行'
                '详细报告后显示每日消耗和余额走势。</div></div>'
                + today_usage_block(health) + recent_usage_block(health))
    chart_daily, _ = trim_daily_series(daily)
    total_7d = daily.get("total_7d")
    total_30d = daily.get("total_30d")
    estimated_days_count = daily.get("estimated_days_count") or 0
    cards = """
<div class="quant-summary">
  <div class="qstat">
    <div class="k">近 7 天消耗（实测）</div>
    <div class="v">{seven}</div>
    <div class="s">跨平台原始积分 · {seven_sub}</div>
  </div>
  <div class="qstat">
    <div class="k">近 30 天消耗（实测）</div>
    <div class="v">{thirty}</div>
    <div class="s">按快照结束日归属 · {thirty_sub}</div>
  </div>
  <div class="qstat">
    <div class="k">30 天覆盖</div>
    <div class="v">{coverage} / 30 天</div>
    <div class="s">实测差分 · 估算回填 {estimated} 天</div>
  </div>
</div>
""".format(
        seven="—" if total_7d is None else fmt_num(total_7d),
        thirty="—" if total_30d is None else fmt_num(total_30d),
        seven_sub=esc(_compare_text(health.get("_period_stats"), 7)),
        thirty_sub=esc(_compare_text(health.get("_period_stats"), 30)),
        coverage=measured,
        estimated=estimated_days_count,
    )
    balance_grid = platform_balance_grid(chart_daily)
    charts = (
        '<div class="trend-grid">'
        '<div class="chart-card"><div class="chart-title">每日消耗</div>'
        '<div class="chart-sub">按平台堆叠；浅色为估算回填</div>%s</div>'
        '<div class="chart-card"><div class="chart-title">总余额走势</div>'
        '<div class="chart-sub">采样日的跨平台余额合计</div>%s</div>%s'
        '</div>' % (
            stacked_bar_svg(chart_daily), balance_line_svg(chart_daily),
            ('<div class="chart-card span-2"><div class="chart-title">分平台余额</div>'
             '<div class="chart-sub">30 天采样，按平台各自量程；缺失日期沿用上一次采样</div>'
             '%s</div>' % balance_grid) if balance_grid else "")
    )
    legend = "".join(
        '<span><i class="legend-dot" style="background:%s"></i>%s</span>'
        % (platform["accent"], esc(platform["name"]))
        for platform in PLATFORMS)
    legend += ('<span><i class="legend-dot" style="background:var(--muted);opacity:.45">'
               '</i>估算回填（半透明）</span>')
    return (cards + charts + '<div class="chart-legend">%s</div>' % legend
            + today_usage_block(health) + recent_usage_block(health))


def trend_note(health):
    daily = health.get("_usage_daily") or {}
    measured = int(daily.get("measured_days") or 0)
    if not daily or measured == 0:
        return ""
    _, chart_start = trim_daily_series(daily)
    estimated_total = daily.get("estimated_total") or 0
    estimated_days_count = daily.get("estimated_days_count") or 0
    note = ("浅色为估算回填：首次快照前的累计 used 按平台起始日到首次采样日均摊，"
            "共 %s；起始日来自周期/发放日或到期日推算；卡片只统计实测。"
            "图表从 %s 起；消耗按快照结束日归属，无快照的日期不补点；余额折线按"
            "采样日连接。消耗与获取按包级累计计数器差分：积分包耗尽、过期或补满都"
            "不会丢掉区间；WorkBuddy / MiniMax / Trae 自 2026-11-30 起按包标识追踪。"
            "之前的记录和只有聚合值的 Qoder 仍按旧口径：used 回落且余额下降的区间按"
            "余额差估算（页面上标注为估算段），余额上升、消耗被掩盖的区间跳过；"
            "今日/近三日区块底部会给出余额实际变化，与净变化不等时显示差额。"
            "跨平台积分单位不同，汇总只作数量级参考。实测覆盖 %d/30 天，估算 %d 天。"
            "今日积分变化按当日 00:00 后的快照相减：使用 = 消耗增量；获取 = 新包、"
            "充值与 MiniMax 补满；跨零点样本含前一日尾段；当日无采样显示“—”。"
            "近三日按同一口径累加最近 3 个自然日（含今日），每行标注有效天数，"
            "缺失日期不计入。"
            % (fmt_num(estimated_total), chart_start, measured, estimated_days_count))
    if measured < 2:
        note += " 样本不足 2 天，趋势仅供参考。"
    return note


LOG_RESULT_TEXT = {
    "ALREADY": "今日已签",
    "CLAIMED": "已领取",
    "exit=0; refresh=no": "已执行",
    "exit=0; refresh=yes": "已执行并刷新",
}


def log_result_text(value):
    """Human wording for a raw sign-in result code."""
    key = str(value or "").strip()
    return LOG_RESULT_TEXT.get(key, key)


def truncate(text, limit=110):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def by_key(rows, key, value):
    for row in rows or []:
        if row.get(key) == value:
            return row
    return {}


def expiry_label(online):
    """Use exact date when known; otherwise show the documented upper bound."""
    if not online:
        return "—"
    expire = online.get("expire_at")
    if expire:
        return str(expire)[5:]
    for pack in online.get("packs") or []:
        if pack.get("expire_at"):
            return str(pack["expire_at"])[5:]
    for pack in online.get("packs") or []:
        days = pack.get("days_left")
        if days is None:
            continue
        try:
            days = float(days)
        except (TypeError, ValueError):
            continue
        if days < 0:
            continue
        prefix = "≤" if "上限" in str(pack.get("kind") or "") else "约"
        return "%s%d 天" % (prefix, max(0, math.ceil(days)))
    return "—"


def card_html(platform, health):
    task = by_key(health.get("tasks"), "Task", platform["task"])
    token = by_key(health.get("tokens"), "Platform", platform["token"])
    log = by_key(health.get("logs"), "Platform", platform["log"])
    online = by_key(health.get("_online"), "platform", platform["online"])
    status = worst(task.get("Status", "FAIL"), token.get("Status", "INFO"),
                   log.get("Status", "INFO"))
    online_ok = online.get("status") == "ok"
    online_label = "在线" if online_ok else "未查询"
    credit = fmt_num(online.get("remaining")) if online_ok else "—"
    # 包内已用 / 有效包总额：只认“未过期队列”（含已用完未过期的包）。
    # 平台无包级队列（字段为 null）显示 —；字段缺失（旧快照）才回退旧口径。
    if online_ok and "used_unexpired" in online:
        used = fmt_num(online.get("used_unexpired")) if online.get("used_unexpired") is not None else "—"
        total = fmt_num(online.get("total_unexpired")) if online.get("total_unexpired") is not None else "—"
        scope_note = "未过期口径（含已用完未过期的包），不含已过期"
    else:
        used = fmt_num(online.get("used")) if online_ok else "—"
        total = fmt_num(online.get("total")) if online_ok else "—"
        scope_note = "旧快照：当前有效包口径" if online_ok else ""
    pct = ""
    try:
        if online_ok and online.get("total"):
            ratio = max(0.0, min(100.0, float(online["remaining"]) / float(online["total"]) * 100))
            pct = '<div class="meter"><span style="width:%.1f%%;background:%s"></span></div>' % (
                ratio, platform["accent"])
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    expiry_note = ""
    if online_ok:
        # 临期提示行统一显示最近的一个到期日（按日汇总），不再用"7 天内到期"窗口：
        # 精确日期在下方"额度到期"行，这里回答"最近哪个包要过期、还有多少天"。
        parts = []
        nearest = nearest_expiry(online.get("packs"))
        note = nearest_expiry_note(nearest)
        if note:
            parts.append(note)
        if platform["name"] == "WorkBuddy":
            # 周期额度是刷新不是过期，单列一行（count_for_expiry=False 的包不进 nearest）
            cycle = nearest_cycle(online.get("packs"))
            if cycle:
                reset_at = cycle["expire_at"][5:10] or cycle["expire_at"]
                parts.append("周期额度 %s · %s 重置"
                             % (fmt_num(cycle["remaining"]), reset_at))
        if parts:
            expiry_note = '<div class="card-expiry-note">%s</div>' % "".join(
                '<span>%s</span>' % esc(part) for part in parts)
        else:
            expiry_note = ('<div class="card-expiry-note is-empty">'
                           '<span>暂无到期积分</span></div>')
    online_note = ""
    if not online_ok:
        online_note = '<div class="note">%s</div>' % esc(online.get("detail") or "本次未查询在线额度")
    # 累计已用：本栈历史快照全量差分累计（估算；追踪期精确、更早估算），
    # 含已过期/已用完的包；不展示平台自报的 used 口径。
    history_total = (health.get("_history_total") or {}).get(platform["name"]) or {}
    cumulative = "—" if history_total.get("total") is None else fmt_num(history_total["total"])
    cum_start = history_total.get("start")
    cum_note = ("自 %s 起 · 历史差分估算" % cum_start) if cum_start else "无历史快照"
    token_days = token.get("Days")
    token_detail = token.get("Detail") or ""
    if token_days not in (None, "-", ""):
        token_detail = "剩余 %s 天" % token_days
    if platform["name"] == "MiniMax Code" and token_detail == "auth-state=authenticated":
        token_detail = "本地登录态已认证"
    log_result = log.get("LastResult") or "—"
    if platform["name"] == "Trae CN" and str(log_result).startswith("exit=0"):
        log_result = "今日已签 · 无轮换" if "refresh=unknown" in str(log_result) or "refresh=no" in str(log_result) else "今日已签"
    log_detail = log.get("Detail") or ("无日志（silent 模式）" if log.get("Status") == "INFO" else "")
    return """
<article class="card status-{status}" style="--accent:{accent}" data-platform="{name}">
  <div class="card-top">
    <div>
      <div class="platform">{name}</div>
      <div class="subtle">{task_state} · {next_run}</div>
    </div>
    {badge}
  </div>
  <div class="credit-row">
    <div>
      <div class="credit">{credit}</div>
      <div class="subtle">剩余额度 <span class="dot-inline {online_class}">{online_label}</span></div>
    </div>
  </div>
  <div class="expiry-slot">{expiry_note}</div>
  {pct}
  <div class="facts" title="{scope_note}">
    <div><span>包内已用</span><b>{used}</b></div>
    <div><span>有效包总额</span><b>{total}</b></div>
  </div>
  <div class="line" style="margin-top:12px"><span>额度到期</span><b>{expire}</b></div>
  <div class="line" title="{cum_note}"><span>累计已用（估算）</span><b>{cumulative}</b></div>
  <div class="subtle" style="text-align:right;margin-top:-6px">{cum_note}</div>
  <div class="divider"></div>
  <div class="line"><span>登录凭证</span><b>{token_detail}</b></div>
  <div class="line"><span>最近日志</span><b>{log_result}</b></div>
  <div class="line"><span>日志时间</span><b>{log_time}</b></div>
  {online_note}
</article>
""".format(
        status=STATUS_CLASS[status],
        accent=platform["accent"],
        name=esc(platform["name"]),
        task_state=esc(task.get("State", "Missing")),
        next_run=esc(task.get("NextRun", "n/a")),
        badge=badge(status),
        credit=esc(credit),
        expiry_note=expiry_note,
        pct=pct,
        used=esc(used),
        total=esc(total),
        scope_note=esc(scope_note),
        cumulative=esc(cumulative),
        cum_note=esc(cum_note),
        expire=esc(expiry_label(online) if online_ok else "—"),
        token_detail=esc(token_detail),
        log_result=esc(truncate(log_result_text(log_result), 42)),
        log_time=esc(log.get("LastWrite", "—")),
        online_class="ok" if online_ok else "muted",
        online_label=online_label,
        online_note=online_note,
    )


HINT_SHORT = {
    "正常": "正常",
    "未查询": "未查",
    "无消耗样本": "缺样",
    "跑道不足 7 天": "不足",
    "7 天内到期": "到期",
}


EXPIRY_LABELS = {"e3": "3天到期", "e7": "7天到期", "e15": "15天到期", "e30": "30天到期"}


def expiry_cells(items):
    """Render the 3/7/15/30-day expiry cells; zero values stay muted."""
    out = []
    for kind, value in items:
        try:
            empty = not float(value)
        except (TypeError, ValueError):
            empty = True
        cls = "num %s%s" % (kind, " is-zero" if empty else "")
        out.append('<td class="%s" data-label="%s">%s</td>'
                   % (cls, EXPIRY_LABELS.get(kind, ""), fmt_num(value)))
    return "".join(out)


def runway_hint_short(row):
    """Two-character label for the runway table hint column."""
    return HINT_SHORT.get(runway_hint(row), "提示")


def runway_hint(row):
    status = row.get("status")
    if status == "unavailable":
        return "未查询"
    if status == "ok":
        return "正常"
    if row.get("burn_source") == "none":
        return "无消耗样本"
    runway = row.get("effective_runway")
    if runway is not None and runway < 7:
        return "跑道不足 7 天"
    return "7 天内到期"


def runway_note(health):
    data = health.get("_runway") or {}
    note = ("跑道用最近 7 天实测日均消耗计算；无消耗样本时按 0 消耗估算到期上限。"
            "3/7/15/30 天到期是不考虑消耗的到期量，含当前周期的周期额度；周期额度按"
            "“本周期的一笔一次性包”计入到期列，并计入余额和消耗跑道（余额 ÷ 日均），"
            "但不作为到期跑道上限；各平台积分不能互相转移，总余额只作数量级参考。本区块只读，"
            "不领取、不触碰登录凭证。")
    alerts = data.get("alerts") or []
    if alerts:
        note += " 需关注：" + "；".join(alerts) + "。"
    return note


def runway_section(health):
    data = health.get("_runway") or {}
    rows = data.get("platforms") or []
    if not rows:
        return ('<div class="panel"><div class="note">本次未查询在线额度，'
                '无法计算跑道与到期数据。</div></div>')

    total = data.get("total_balance")
    exp30 = data.get("total_expiring_30")
    try:
        exp30_pct = (float(exp30) / float(total)) if total and exp30 is not None else 0.0
    except (TypeError, ValueError, ZeroDivisionError):
        exp30_pct = 0.0
    exp30_pct_text = ("%.1f%%" % (exp30_pct * 100)) if exp30_pct < 0.1 else ("%.0f%%" % (exp30_pct * 100))
    shortest = data.get("shortest") or {}
    if shortest:
        short_text = "%s · %s" % (shortest.get("platform"),
                                  fmt_days(shortest.get("days")))
        short_sub = "受%s约束" % ("消耗速度" if shortest.get("reason") == "消耗"
                                  else "到期日")
    else:
        short_text, short_sub = "—", "没有可用消耗样本"

    summary = """
<div class="runway-summary">
  <div class="qstat">
    <div class="k">总余额</div>
    <div class="v">{total}</div>
    <div class="s">五个平台合计；单位不同，仅作数量级参考</div>
  </div>
  <div class="qstat">
    <div class="k">最短跑道</div>
    <div class="v">{short}</div>
    <div class="s">{short_sub}</div>
  </div>
  <div class="qstat">
    <div class="k">7 天内到期</div>
    <div class="v">{expiring7}</div>
    <div class="s">不考虑消耗的到期量（含周期额度）</div>
  </div>
  <div class="qstat">
    <div class="k">30 天内到期</div>
    <div class="v">{expiring30}</div>
    <div class="s">占总余额 {pct}；不考虑消耗（含周期额度）</div>
  </div>
</div>
""".format(
        total=fmt_num(total),
        short=esc(short_text),
        short_sub=esc(short_sub),
        expiring7=fmt_num(data.get("total_expiring_7")),
        expiring30=fmt_num(exp30),
        pct=exp30_pct_text,
    )

    def mini_runway(row):
        effective = row.get("effective_runway")
        expiry = row.get("expiry_runway")
        if effective is None:
            return '<span class="mini-empty">—</span>'
        try:
            eff = float(effective)
        except (TypeError, ValueError):
            return '<span class="mini-empty">—</span>'
        tone = "red" if eff < 7 else ("yellow" if eff < 15 else "blue")
        fill_pct = max(0.0, min(100.0, eff / RUNWAY_AXIS_DAYS * 100.0))
        expiry_pct = None
        if expiry is not None:
            try:
                expiry_pct = max(0.0, min(100.0, float(expiry) / RUNWAY_AXIS_DAYS * 100.0))
            except (TypeError, ValueError):
                expiry_pct = None
        sub = "到期 %s" % (fmt_days(expiry) if expiry is not None else "—")
        consumption = row.get("consumption_runway")
        title_bits = []
        if consumption is not None:
            title_bits.append("消耗 %s" % fmt_days(consumption))
        if expiry is not None:
            title_bits.append("到期 %s" % fmt_days(expiry))
        title_bits.append("有效 %s" % fmt_days(effective))
        title_text = " · ".join(title_bits)
        aria = "跑道：有效 %s" % fmt_days(effective)
        if consumption is not None:
            aria += "，消耗跑道 %s" % fmt_days(consumption)
        if expiry is not None:
            aria += "，到期上限 %s" % fmt_days(expiry)
        expiry_line = ""
        if expiry_pct is not None:
            expiry_line = '<span class="mini-expiry" style="left:%.2f%%"></span>' % expiry_pct
        return (
            f'<div class="mini-runway tone-{tone}" title="{esc(title_text)}">'
            f'<div class="mini-runway-top">'
            f'<span class="mini-runway-days">{fmt_days(effective)}</span>'
            f'<span class="mini-runway-sub" title="{esc(sub)}">{esc(sub)}</span>'
            f'</div>'
            f'<div class="mini-track" role="img" aria-label="{esc(aria)}">'
            f'<span class="mini-fill" style="width:{fill_pct:.2f}%"></span>'
            f'{expiry_line}'
            f'<span class="mini-tick" style="left:{3 / RUNWAY_AXIS_DAYS * 100:.2f}%"></span>'
            f'<span class="mini-tick" style="left:{7 / RUNWAY_AXIS_DAYS * 100:.2f}%"></span>'
            f'<span class="mini-tick" style="left:{15 / RUNWAY_AXIS_DAYS * 100:.2f}%"></span>'
            f'<span class="mini-tick" style="left:{30 / RUNWAY_AXIS_DAYS * 100:.2f}%"></span>'
            f'</div>'
            f'</div>'
        )

    body = []
    for row in rows:
        if row.get("status") == "unavailable":
            body.append(
                '<tr class="muted" data-platform="%s"><td data-label="平台"><b>%s</b></td>'
                '<td class="mini-empty" data-label="跑道">—</td>'
                '<td class="num" data-label="日均">—</td>'
                '<td class="num" data-label="余额">—</td>'
                '<td class="num e3 is-zero">—</td><td class="num e7 is-zero">—</td>'
                '<td class="num e15 is-zero">—</td><td class="num e30 is-zero">—</td>'
                '<td class="runway-hint muted" data-label="提示">未查</td></tr>'
                % (esc(row.get("platform")), esc(row.get("platform"))))
            continue
        burn_text = ("无样本" if row.get("burn_source") == "none"
                     else fmt_num(row.get("daily_burn")))
        body.append(
            '<tr data-platform="%s"><td data-label="平台"><b>%s</b></td>'
            '<td data-label="跑道">%s</td>'
            '<td class="num" data-label="日均">%s</td>'
            '<td class="num" data-label="余额">%s</td>'
            '%s'
            '<td class="runway-hint %s" title="%s" data-label="提示">%s</td></tr>' % (
                esc(row.get("platform")),
                esc(row.get("platform")),
                mini_runway(row),
                burn_text,
                fmt_num(row.get("balance")),
                expiry_cells((
                    ("e3", row.get("expiring_3")),
                    ("e7", row.get("expiring_7")),
                    ("e15", row.get("expiring_15")),
                    ("e30", row.get("expiring_30")),
                )),
                {"ok": "ok", "warn": "warn"}.get(row.get("status"), "muted"),
                esc(row.get("note") or ""),
                esc(runway_hint_short(row)),
            ))
    total_row = (
        '<tr class="total-row"><td data-label="平台"><b>合计</b></td>'
        '<td class="mini-empty">—</td>'
        '<td class="num">—</td>'
        '<td class="num" data-label="余额">%s</td>'
        '%s'
        '<td class="runway-hint muted">—</td></tr>' % (
            fmt_num(total),
            expiry_cells((
                ("e3", data.get("total_expiring_3")),
                ("e7", data.get("total_expiring_7")),
                ("e15", data.get("total_expiring_15")),
                ("e30", data.get("total_expiring_30")),
            )),
        ))
    table_html = (
        '<div class="table-wrap"><table class="runway-table">'
        '<thead><tr><th>平台</th><th>跑道</th><th class="num">日均</th>'
        '<th class="num">余额</th><th class="num e3">3天到期</th>'
        '<th class="num e7">7天到期</th>'
        '<th class="num e15">15天到期</th><th class="num e30">30天到期</th>'
        '<th>提示</th></tr></thead>'
        '<tbody>%s%s</tbody></table></div>'
        '<div class="runway-table-note">跑道条按 35 天轴，超过 35 天显示满格；'
        '悬停看消耗/到期。到期列按 3/7/15/30 天累计，含当前周期额度（周期额度按'
        '本周期一笔一次性包计，计入消耗跑道但不作到期上限）。Qoder 加购配额按 30 天上限估算，'
        '不是官方逐包到期日。</div>'
        % ("".join(body), total_row))
    return summary + table_html


def expiry_tone(days):
    """到期紧急度配色：3/7/15/30 天四档，35 天内其余用中性色。"""
    if days is None:
        return "#60a5fa"
    for limit, color in ((3, "#f43f5e"), (7, "#fb923c"), (15, "#fbbf24"), (30, "#60a5fa")):
        if days <= limit:
            return color
    return "#64748b"


def expiry_bars_svg(buckets, name):
    """35 天到期分布：一根柱是一个到期日，柱高按当日到期量。"""
    width, height = 344, 92
    top, bottom = 6, 20
    plot_h = height - top - bottom
    slot = width / float(RUNWAY_AXIS_DAYS)
    bar_w = max(3.0, slot * 0.5)
    peak = max([item["amount"] for item in buckets] or [0]) or 1.0
    parts = ['<line x1="0" y1="%d" x2="%d" y2="%d" stroke="var(--line-strong)"/>'
             % (top + plot_h, width, top + plot_h)]
    for day in (3, 7, 15, 30):
        x = day * slot
        parts.append(
            '<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="var(--line)" '
            'stroke-dasharray="2 3"/>' % (x, top, x, top + plot_h))
    for item in buckets:
        bar_h = max(4.0, plot_h * item["amount"] / peak)
        x = item["offset"] * slot + (slot - bar_w) / 2
        y = top + plot_h - bar_h
        parts.append(
            '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="2" fill="%s" '
            'opacity=".95"><title>%s · %s：%s 积分</title></rect>'
            % (x, y, bar_w, bar_h, expiry_tone(item["days"]), esc(name),
               esc(item["label"]), esc(fmt_num(item["amount"]))))
    parts.append('<text x="0" y="%d" fill="var(--muted)" font-size="9.5">今天</text>'
                 % (height - 5))
    for day in (7, 15, 30):
        parts.append(
            '<text x="%.1f" y="%d" fill="var(--muted)" font-size="9.5" '
            'text-anchor="middle">%d 天</text>' % (day * slot, height - 5, day))
    parts.append('<text x="%d" y="%d" fill="var(--muted)" font-size="9.5" '
                 'text-anchor="end">%d 天</text>' % (width, height - 5, RUNWAY_AXIS_DAYS))
    return ('<svg viewBox="0 0 %d %d" role="img" aria-label="%s 到期分布">%s</svg>'
            % (width, height, esc(name), "".join(parts)))


def _expiry_offset(day_str, days, today):
    """到期日在 35 天轴上的位置；日期解析失败时退回 days_left。"""
    try:
        offset = (datetime.strptime(day_str, "%Y-%m-%d").date() - today).days
    except (TypeError, ValueError):
        offset = int(math.ceil(days)) if days is not None else 0
    return max(0, min(RUNWAY_AXIS_DAYS - 1, offset))


def _countdown(offset):
    """按到期日在轴上的位置给出倒计时，和日期列保持同一口径。"""
    if offset <= 0:
        return "今天"
    if offset == 1:
        return "明天"
    return "%d 天" % offset


def expiry_detail_section(health):
    """到期明细：每个平台一张卡，最近到期日 + 35 天到期分布。

    日期来自各平台接口的逐包到期日；Qoder 加购包由签到日志重建（领取 + 30 天），
    日志没记录的领取按"不晚于最早记录包"估算，估不出来时归入"日期未知"。
    """
    today = datetime.now().date()
    cards = []
    for platform in PLATFORMS:
        online = by_key(health.get("_online"), "platform", platform["online"]) or {}
        if online.get("status") != "ok":
            continue
        groups = {}
        kinds = {}
        later = 0.0
        later_days = set()
        unknown = 0.0
        for pack in online.get("packs") or []:
            if not pack.get("count_for_expiry", True):
                continue
            try:
                remaining = float(pack.get("remaining") or 0)
            except (TypeError, ValueError):
                continue
            if remaining <= 0:
                continue
            expire_at = str(pack.get("expire_at") or "")
            kind = str(pack.get("kind") or "")
            short = kind.split(" ·")[0].strip()
            days = None
            try:
                days = float(pack.get("days_left")) if pack.get("days_left") is not None else None
            except (TypeError, ValueError):
                days = None
            if not expire_at:
                unknown += remaining
                continue
            if days is not None and days > RUNWAY_AXIS_DAYS:
                later += remaining
                later_days.add(expire_at[:10])
                continue
            day = expire_at[:10]
            group = groups.setdefault(day, {"amount": 0.0, "days": days, "kinds": []})
            group["amount"] += remaining
            if days is not None:
                group["days"] = days if group["days"] is None else min(group["days"], days)
            if short and short not in group["kinds"]:
                group["kinds"].append(short)
        if not groups and not later and not unknown:
            continue
        buckets = []
        for day, group in groups.items():
            buckets.append({"date": day, "offset": _expiry_offset(day, group["days"], today),
                            "days": group["days"], "amount": group["amount"],
                            "label": day[5:], "kinds": group["kinds"]})
        buckets.sort(key=lambda item: (item["offset"], item["amount"]))
        total35 = sum(item["amount"] for item in buckets)
        chips = []
        for item in buckets[:3]:
            tone = expiry_tone(item["days"])
            title = "%s 到期 %s 积分（%s）" % (
                item["date"], fmt_num(item["amount"]), "、".join(item["kinds"]) or "积分包")
            chips.append(
                '<span class="exp-chip" style="--tone:%s" title="%s"><b>%s</b>'
                '<i>%s</i><em>%s</em></span>'
                % (tone, esc(title), esc(item["date"][5:]),
                   esc(fmt_num(item["amount"])), esc(_countdown(item["offset"]))))
        if len(buckets) > 3:
            rest = sum(item["amount"] for item in buckets[3:])
            chips.append('<span class="exp-chip is-more" title="其余 %d 个到期日合计 %s 积分">'
                         '<b>另 %d 天</b><i>%s</i></span>'
                         % (len(buckets) - 3, esc(fmt_num(rest)),
                            len(buckets) - 3, esc(fmt_num(rest))))
        foot = []
        if later > 0:
            foot.append("更晚 %s（%d 个到期日）" % (fmt_num(later), len(later_days)))
        if unknown > 0:
            foot.append("日期未知 %s" % fmt_num(unknown))
        cards.append("""
<article class="exp-card" style="--accent:%s" data-platform="%s">
  <div class="exp-head">
    <div class="exp-title"><span class="exp-dot"></span><b>%s</b><small>%d 个到期日</small></div>
    <div class="exp-total"><b>%s</b><small>35 天内到期</small></div>
  </div>
  <div class="exp-chips">%s</div>
  <div class="exp-chart">%s</div>
  %s
</article>""" % (
            platform["accent"], esc(platform["name"]), esc(platform["name"]), len(buckets),
            esc(fmt_num(total35)), "".join(chips),
            expiry_bars_svg(buckets, platform["name"]),
            ('<div class="exp-foot">%s</div>' % "".join(
                "<span>%s</span>" % esc(item) for item in foot)) if foot else ""))
    if not cards:
        return ('<div class="panel"><div class="note">本次未查询在线额度，'
                '无法列出到期明细。</div></div>')
    return ('<div class="expiry-cards">%s</div>'
            '<div class="expiry-note">每个平台一张卡：左边三个最近的到期日（日期 · 积分 · 倒计时），'
            '下面一根柱是一个到期日，柱高按当日到期量，颜色按 3 / 7 / 15 / 30 天紧急度分档；'
            '超过 35 天的按平台合计写在卡片底部。Qoder 加购包按签到日志重建（领取后 30 天，'
            '先到期的先用），日志未记录的领取按"不晚于最早记录包"估算，估不出来的标注'
            '"日期未知"。</div>' % "".join(cards))


def table(headers, rows, row_formatter, table_class=""):
    head = "".join("<th>%s</th>" % esc(h) for h in headers)
    body = "".join(row_formatter(row) for row in rows)
    attr = ' class="%s"' % table_class if table_class else ""
    return ('<div class="table-wrap"><table%s><thead><tr>%s</tr></thead>'
            '<tbody>%s</tbody></table></div>' % (attr, head, body))


LOG_PATHS = {item["name"]: item["log_path"] for item in stack_config.platforms()}


def build_diag(health):
    root = Path(health.get("root") or ".")
    stamp = health.get("generated_at") or ""
    lines = [
        "[%s] OFFLINE HEALTH root=%s overall=%s fail=%s warn=%s" % (
            stamp, health.get("root"), health.get("overall"),
            health.get("fail_count"), health.get("warn_count")),
    ]
    for r in health.get("tasks") or []:
        lines.append(
            "[%s] TASK name=%s platform=%s state=%s result=%s last=%s next=%s missed=%s health=%s" % (
                stamp, r.get("Task"), r.get("Platform"), r.get("State"), r.get("Result"),
                r.get("LastRun"), r.get("NextRun"), r.get("Missed"), r.get("Status")))
    for r in health.get("tokens") or []:
        lines.append(
            "[%s] TOKEN platform=%s expiry=%s days=%s health=%s detail=%s" % (
                stamp, r.get("Platform"), r.get("Expiry"), r.get("Days"),
                r.get("Status"), r.get("Detail")))
    for r in health.get("logs") or []:
        lines.append(
            "[%s] LOG platform=%s size=%s last_write=%s result=%s health=%s detail=%s" % (
                stamp, r.get("Platform"), r.get("Size"), r.get("LastWrite"),
                r.get("LastResult"), r.get("Status"), r.get("Detail")))
    for r in health.get("lifecycle") or []:
        lines.append(
            "[%s] LIFECYCLE item=%s health=%s detail=%s" % (
                stamp, r.get("Item"), r.get("Status"), r.get("Detail")))
    for r in health.get("checks") or []:
        if r.get("Status") in ("FAIL", "WARN"):
            lines.append(
                "[%s] ISSUE level=%s item=%s detail=%s" % (
                    stamp, r.get("Status"), r.get("Item"), r.get("Detail")))
    for r in health.get("_online") or []:
        lines.append(
            "[%s] ONLINE platform=%s status=%s remaining=%s detail=%s" % (
                stamp, r.get("platform"), r.get("status"), r.get("remaining"), r.get("detail")))
    for r in health.get("logs") or []:
        platform = r.get("Platform")
        rel = r.get("Path") or LOG_PATHS.get(platform)
        tail = r.get("Tail")
        if isinstance(tail, str) and tail:
            # 示例数据（tools/make_examples.py）内联的脱敏日志末尾，不再读盘
            lines.append("")
            lines.append("===== LOG %s (%s) =====" % (platform, rel or "内联示例"))
            lines.extend(tail.splitlines() or ["（空日志）"])
            continue
        if not rel:
            continue
        path = root / rel
        lines.append("")
        lines.append("===== LOG %s (%s) =====" % (platform, path))
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
            tail = raw.splitlines()[-100:]
            lines.extend(tail if tail else ["（空日志）"])
        except OSError as exc:
            lines.append("读取失败：%s" % type(exc).__name__)
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--health", required=True)
    parser.add_argument("--online", default="")
    parser.add_argument("--history", default="")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    health = json.loads(Path(args.health).read_text(encoding="utf-8-sig"))
    online = None
    if args.online and Path(args.online).is_file():
        try:
            online = json.loads(Path(args.online).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            online = None
    health["_online"] = (online or {}).get("platforms") or []
    try:
        history = usage_history.load(args.history or None)
        generated_at = (online or {}).get("generated_at")
        health["_usage_stats"] = usage_history.summarize(
            health["_online"], history, generated_at=generated_at)
        health["_usage_daily"] = usage_history.daily_series(
            health["_online"], history, generated_at=generated_at)
        health["_window_stats"] = usage_history.window_stats(
            health["_online"], history, generated_at=generated_at, days=3)
        health["_period_stats"] = usage_history.period_compare(
            health["_online"], history, generated_at=generated_at, windows=(7, 30))
        health["_history_total"] = usage_history.total_consumption(history)
    except Exception:
        health["_usage_stats"] = {}
        health["_usage_daily"] = {}
        health["_window_stats"] = {}
        health["_period_stats"] = {}
        health["_history_total"] = {}
    try:
        health["_runway"] = runway.analyze(
            health["_online"], health.get("_usage_stats"))
    except Exception:
        health["_runway"] = {}

    tasks = health.get("tasks") or []
    logs = health.get("logs") or []
    lifecycle = health.get("lifecycle") or []
    checks = health.get("checks") or []
    overall = health.get("overall", "INFO")
    online_ok = sum(1 for p in health["_online"] if p.get("status") == "ok")
    online_total = len(health["_online"])
    ready = sum(1 for t in tasks if t.get("State") == "Ready")
    fail_count = health.get("fail_count", 0)
    warn_count = health.get("warn_count", 0)
    generated = health.get("generated_at", "")
    try:
        generated = datetime.fromisoformat(generated.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        pass

    cards = "".join(card_html(p, health) for p in PLATFORMS)
    runway_html = runway_section(health)
    expiry_html = expiry_detail_section(health)
    trend_html = trend_section(health)
    try:
        credit_html = credit_value.build_section(
            health["_online"], Path(__file__).with_name("credit_rates.json"),
            [p["online"] for p in PLATFORMS],
            {p["online"]: p["accent"] for p in PLATFORMS})
    except Exception:
        credit_html = ('<div class="panel"><div class="note">'
                       '积分量化暂时不可用。</div></div>')
    notes = []
    for title, note in (
        ("跑道与到期治理", runway_note(health)),
        ("积分趋势", trend_note(health)),
    ):
        if note:
            notes.append('<div class="notes-block"><h3>%s</h3><p>%s</p></div>'
                         % (esc(title), esc(note)))
    notes_html = "".join(notes) or '<div class="note">暂无口径说明。</div>'
    diag_text = esc(build_diag(health))
    diag_js = """<script>
function copyDiag(btn){
  var pre=document.getElementById('diag-text');
  if(!pre){return;}
  var text=pre.textContent;
  function done(){btn.textContent='已复制';setTimeout(function(){btn.textContent='复制日志';},1500);}
  function fallback(){
    var range=document.createRange();range.selectNodeContents(pre);
    var sel=window.getSelection();sel.removeAllRanges();sel.addRange(range);
    try{document.execCommand('copy');done();}catch(e){window.prompt('请手动复制日志',text);}
  }
  if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(text).then(done).catch(fallback);}
  else{fallback();}
}
function openFold(id){
  var el=id&&document.getElementById(id);
  if(el&&el.tagName==='DETAILS'){el.open=true;}
}
document.addEventListener('click',function(e){
  var a=e.target.closest?e.target.closest('a[href^="#"]'):null;
  if(a){openFold(a.getAttribute('href').slice(1));}
});
if(location.hash){openFold(location.hash.slice(1));}
window.addEventListener('hashchange',function(){openFold(location.hash.slice(1));});
var THEME_KEY='signin-stack-theme';
function savedTheme(){var q=location.search.match(/[?&]theme=(light|dark|auto)/);if(q){return q[1];}var t=null;try{t=localStorage.getItem(THEME_KEY);}catch(e){}return (t==='light'||t==='dark')?t:'auto';}
function paintTheme(mode){
  var root=document.documentElement;
  var target=mode;
  if(mode==='auto'){
    var light=window.matchMedia&&window.matchMedia('(prefers-color-scheme: light)').matches;
    target=light?'light':'dark';
  }
  // 首屏脚本已写入相同值；重复 setAttribute 会让整棵树样式失效，必须短路
  if(root.getAttribute('data-theme')!==target){root.setAttribute('data-theme',target);}
  var btns=document.querySelectorAll('[data-theme-set]');
  for(var i=0;i<btns.length;i++){btns[i].setAttribute('aria-pressed',String(btns[i].getAttribute('data-theme-set')===mode));}
}
paintTheme(savedTheme());
document.addEventListener('click',function(e){
  var btn=e.target.closest?e.target.closest('[data-theme-set]'):null;
  if(!btn){return;}
  var mode=btn.getAttribute('data-theme-set');
  try{if(mode==='auto'){localStorage.removeItem(THEME_KEY);}else{localStorage.setItem(THEME_KEY,mode);}}catch(err){}
  paintTheme(mode);
});
if(window.matchMedia){
  var schemeQuery=window.matchMedia('(prefers-color-scheme: light)');
  var onScheme=function(){if(savedTheme()==='auto'){paintTheme('auto');}};
  if(schemeQuery.addEventListener){schemeQuery.addEventListener('change',onScheme);}
  else if(schemeQuery.addListener){schemeQuery.addListener(onScheme);}
}
(function(){
  var tip=document.createElement('div');
  tip.className='chart-tip';
  tip.setAttribute('role','tooltip');
  var tipMounted=false;
  var active=null, cursor=null;

  function mountTip(){
    if(tipMounted){return;}
    tipMounted=true;
    document.body.appendChild(tip);
  }

  // 惰性迁移：只有真正悬停/聚焦到某个数据点时，才把它的原生 title 换成 data-tip。
  // 这样首屏完全不做 DOM 遍历（曾导致 ~190ms 的解析期重排）。
  function adopt(node){
    if(node.getAttribute('data-tip')!==null){return true;}
    var t=node.querySelector('title');
    if(!t){return false;}
    node.setAttribute('data-tip',t.textContent);
    node.removeChild(t);
    node.setAttribute('role','img');
    node.setAttribute('aria-label',node.getAttribute('data-tip'));
    node.setAttribute('class',(node.getAttribute('class')||'')+' tip-target');
    return true;
  }

  function columnOf(node){
    var svg=node.ownerSVGElement;
    if(!svg||node.tagName!=='rect'){return [node];}
    var x=node.getAttribute('x');
    if(x===null){return [node];}
    var all=svg.querySelectorAll('rect'), out=[], i;
    for(i=0;i<all.length;i++){
      if(all[i].getAttribute('x')===x){out.push(all[i]);}
    }
    return out.length?out:[node];
  }

  function place(x,y){
    tip.style.left='0px';
    tip.style.top='0px';
    var w=tip.offsetWidth, h=tip.offsetHeight, pad=10;
    var left=Math.max(pad,Math.min(window.innerWidth-w-pad,x+14));
    var top=y-h-14;
    if(top<pad){top=y+18;}
    tip.style.left=left+'px';
    tip.style.top=top+'px';
  }

  function show(node,ev){
    if(!adopt(node)){return;}
    hide();
    mountTip();
    var group=columnOf(node), i;
    for(i=0;i<group.length;i++){group[i].classList.add('is-hot');}
    var svg=node.ownerSVGElement;
    if(svg){svg.classList.add('has-hot');}
    if(node.tagName==='circle'&&svg){
      var vb=svg.viewBox&&svg.viewBox.baseVal;
      if(vb){
        if(!cursor||cursor.ownerSVGElement!==svg){
          cursor=svg.querySelector('.tip-cursor');
          if(!cursor){
            cursor=document.createElementNS('http://www.w3.org/2000/svg','line');
            cursor.setAttribute('class','tip-cursor');
            svg.appendChild(cursor);
          }
        }
        var cx=node.getAttribute('cx');
        cursor.setAttribute('x1',cx);
        cursor.setAttribute('x2',cx);
        cursor.setAttribute('y1',vb.y);
        cursor.setAttribute('y2',vb.y+vb.height);
        cursor.style.display='';
      }
    }
    tip.textContent=node.getAttribute('data-tip')||'';
    tip.classList.add('is-on');
    if(ev&&ev.clientX){place(ev.clientX,ev.clientY);}
    else{
      var r=node.getBoundingClientRect();
      place(r.left+r.width/2,r.top+r.height/2);
    }
    active=node;
  }

  function hide(){
    if(active){
      var group=columnOf(active), i;
      for(i=0;i<group.length;i++){group[i].classList.remove('is-hot');}
      var svg=active.ownerSVGElement;
      if(svg){svg.classList.remove('has-hot');}
      if(cursor){cursor.style.display='none';}
    }
    active=null;
    if(tipMounted){tip.classList.remove('is-on');}
  }

  function targetOf(ev){
    var el=ev.target;
    if(!el){return null;}
    var svg=el.ownerSVGElement;
    if(svg){
      if(el.tagName==='rect'){return el;}
      if(el.tagName==='circle'){return el;}
      return null;
    }
    return null;
  }

  document.addEventListener('mouseover',function(e){
    var t=targetOf(e);
    if(t){show(t,e);}
  },true);
  document.addEventListener('mouseout',function(e){
    var t=targetOf(e);
    if(t){hide();}
  },true);
  document.addEventListener('focusin',function(e){
    var t=targetOf(e);
    if(t){show(t,null);}
  });
  document.addEventListener('focusout',function(e){
    var t=targetOf(e);
    if(t){hide();}
  });
  document.addEventListener('pointerdown',function(e){
    var t=targetOf(e);
    if(t){show(t,e);}
  });
  // 键盘可达：每个柱列只给首根柱子一个停靠点（只加属性，不动 DOM 结构）
  var charts=document.querySelectorAll('svg'), ci, ri;
  for(ci=0;ci<charts.length;ci++){
    var bars=charts[ci].querySelectorAll('rect'), seen={};
    for(ri=0;ri<bars.length;ri++){
      var bx=bars[ri].getAttribute('x');
      if(bx===null||seen[bx]){continue;}
      seen[bx]=1;
      bars[ri].setAttribute('tabindex','0');
      bars[ri].setAttribute('class',(bars[ri].getAttribute('class')||'')+' tip-target');
    }
    var dots=charts[ci].querySelectorAll('circle');
    for(ri=0;ri<dots.length;ri++){
      dots[ri].setAttribute('tabindex','0');
      dots[ri].setAttribute('class',(dots[ri].getAttribute('class')||'')+' tip-target');
    }
  }

  window.addEventListener('scroll',hide,{passive:true});
})();
(function(){
  var linked=document.querySelectorAll('[data-platform]');
  function mark(name,on){
    for(var i=0;i<linked.length;i++){
      if(linked[i].getAttribute('data-platform')===name){linked[i].classList.toggle('is-linked',on);}
    }
  }
  document.addEventListener('mouseover',function(e){
    var t=e.target.closest?e.target.closest('[data-platform]'):null;
    if(t){mark(t.getAttribute('data-platform'),true);}
  },true);
  document.addEventListener('mouseout',function(e){
    var t=e.target.closest?e.target.closest('[data-platform]'):null;
    if(t){mark(t.getAttribute('data-platform'),false);}
  },true);

  var nav=document.querySelector('.section-nav');
  if(nav){
    var anchors=nav.querySelectorAll('a'), items=[], i;
    for(i=0;i<anchors.length;i++){
      var sec=document.getElementById(anchors[i].getAttribute('href').slice(1));
      if(sec){items.push({link:anchors[i],el:sec});}
    }
    function setActive(id){
      for(var k=0;k<items.length;k++){
        items[k].link.classList.toggle('is-active',items[k].el.id===id);
      }
    }
    if('IntersectionObserver' in window&&items.length){
      var pending=false;
      var updateActive=function(){
        pending=false;
        var y=(window.scrollY||document.documentElement.scrollTop||0)+150;
        var cur=null;
        for(var k=0;k<items.length;k++){
          var el=items[k].el;
          var top=el.getBoundingClientRect().top+(window.scrollY||0);
          if(top<=y){cur=el.id;}
        }
        if(!cur&&items.length){cur=items[0].el.id;}
        setActive(cur);
      };
      var schedule=function(){
        if(pending){return;}
        pending=true;
        if(window.requestAnimationFrame){window.requestAnimationFrame(updateActive);}
        else{setTimeout(updateActive,60);}
      };
      window.addEventListener('scroll',schedule,{passive:true});
      window.addEventListener('resize',schedule,{passive:true});
      schedule();
    }

    var top=document.createElement('button');
    top.type='button';
    top.className='to-top';
    top.setAttribute('aria-label','返回顶部');
    top.textContent='↑';
    var mountTop=function(){document.body.appendChild(top);};
    if(window.requestAnimationFrame){window.requestAnimationFrame(mountTop);}else{setTimeout(mountTop,0);}
    top.addEventListener('click',function(){window.scrollTo({top:0,behavior:'smooth'});});
    var onScroll=function(){
      var y=window.scrollY||document.documentElement.scrollTop||document.body.scrollTop||0;
      top.classList.toggle('is-on',y>420);
    };
    window.addEventListener('scroll',onScroll,{passive:true});
    onScroll();
  }

  var FOLD_KEY='signin-stack-folds';
  function foldState(){try{return JSON.parse(localStorage.getItem(FOLD_KEY)||'{}');}catch(e){return {};}}
  var folds=document.querySelectorAll('details[id], details.diag');
  var restoreFolds=function(){
    var saved=foldState();
    for(var f=0;f<folds.length;f++){
      var key=folds[f].id||('diag'+f);
      folds[f].setAttribute('data-fold',key);
      if(Object.prototype.hasOwnProperty.call(saved,key)){folds[f].open=!!saved[key];}
      folds[f].addEventListener('toggle',function(){
        var state=foldState();
        state[this.getAttribute('data-fold')]=this.open;
        try{localStorage.setItem(FOLD_KEY,JSON.stringify(state));}catch(e){}
      });
    }
  };
  if(window.requestAnimationFrame){window.requestAnimationFrame(restoreFolds);}else{setTimeout(restoreFolds,0);}

  // 锚点跳到折叠板块时先展开，再定位，避免滚动落点偏移
  document.addEventListener('click',function(e){
    var a=e.target.closest?e.target.closest('a[href^="#"]'):null;
    if(!a){return;}
    var id=a.getAttribute('href').slice(1);
    var target=id?document.getElementById(id):null;
    if(target&&target.tagName==='DETAILS'&&!target.open){
      e.preventDefault();
      target.open=true;
      target.scrollIntoView({block:'start'});
      if(window.history&&history.replaceState){history.replaceState(null,'','#'+id);}
    }
  });
  // 打印时展开全部折叠区，避免内容缺失
  window.addEventListener('beforeprint',function(){
    var all=document.querySelectorAll('details'), i;
    for(i=0;i<all.length;i++){
      if(!all[i].open){all[i].setAttribute('data-print-closed','1');all[i].open=true;}
    }
  });
  window.addEventListener('afterprint',function(){
    var closed=document.querySelectorAll('details[data-print-closed]'), i;
    for(i=0;i<closed.length;i++){closed[i].removeAttribute('data-print-closed');closed[i].open=false;}
  });

  var jump=document.querySelector('.pill[data-jump]');
  if(jump){
    jump.addEventListener('click',function(){
      var target=document.querySelector(this.getAttribute('data-jump'));
      if(!target){return;}
      target.scrollIntoView({behavior:'smooth',block:'center'});
      target.classList.remove('flash');
      void target.offsetWidth;
      target.classList.add('flash');
    });
  }
})();
</script>"""
    def _column_varies(key):
        """True when the column carries information for at least one row."""
        for row in tasks:
            value = str(row.get(key) if row.get(key) is not None else 0).strip()
            if value not in ("", "0", "0.0", "None"):
                return True
        return False

    show_result = _column_varies("Result")
    show_missed = _column_varies("Missed")
    task_columns = ["任务", "平台", "状态", "上次运行"]
    if show_result:
        task_columns.append("结果")
    task_columns.append("下次运行")
    if show_missed:
        task_columns.append("错过")

    def task_row(row):
        cells = ["<b>%s</b>" % esc(row.get("Task")), esc(row.get("Platform")),
                 esc(row.get("State")), esc(row.get("LastRun"))]
        if show_result:
            cells.append(esc(row.get("Result")))
        cells.append(esc(row.get("NextRun")))
        if show_missed:
            cells.append(esc(row.get("Missed")))
        return "<tr>%s</tr>" % "".join("<td>%s</td>" % cell for cell in cells)

    task_html = table(task_columns, tasks, task_row)
    def log_row(row):
        raw_result = str(row.get("LastResult") or "").strip()
        result_cell = ('<td title="%s">%s</td>' % (
            esc(raw_result or "无记录"), esc(log_result_text(raw_result) or "—")))
        detail = str(row.get("Detail") or "").strip()
        if raw_result and detail.startswith(raw_result):
            # 结果码已在“最后结果”列单独显示，说明列不再重复前缀
            detail = detail[len(raw_result):].lstrip(":： ").strip()
        return ("<tr><td><b>%s</b></td><td>%s</td>%s<td>%s</td>"
                '<td class="muted"><span class="log-detail">%s</span></td></tr>' % (
                    esc(row.get("Platform")), esc(row.get("LastWrite")), result_cell,
                    badge(row.get("Status")),
                    esc(truncate(detail, 220) or "—")))

    log_html = table(
        ["平台", "最后写入", "最后结果", "健康", "说明"],
        logs,
        log_row,
        table_class="log-table",
    )
    lifecycle_html = "".join(
        '<div class="mini"><span>%s</span>%s<small>%s</small></div>' % (
            esc(r.get("Item")), badge(r.get("Status")), esc(r.get("Detail")))
        for r in lifecycle
    )
    issues = [c for c in checks if c.get("Status") in ("FAIL", "WARN")]
    issue_html = "".join(
        '<li><span class="badge %s">%s</span> <b>%s</b> %s</li>' % (
            STATUS_CLASS.get(c.get("Status"), "info"),
            esc(STATUS_TEXT.get(c.get("Status"), c.get("Status"))),
            esc(c.get("Item")), esc(c.get("Detail")))
        for c in issues
    ) or "<li class=\"muted\">没有需要关注的健康问题。</li>"
    unavailable = [p for p in health["_online"] if p.get("status") != "ok"]
    unavailable_html = "".join(
        '<li><b>%s</b> %s</li>' % (esc(p.get("platform")), esc(p.get("detail") or "未查询"))
        for p in unavailable
    )
    mode = "ONLINE" if online_total else "OFFLINE"
    mode_note = (("在线查询 %d/%d 成功；不领取，仅 MiniMax 登录凭证过期时在本地续期" % (online_ok, online_total))
                 if online_total else "本次未查询在线额度；仅使用本地离线数据")
    mode_note += "；本页为生成时快照，刷新请重新运行“签到健康检查”"
    overall_class = STATUS_CLASS.get(overall, "info")
    jump_attr = (' data-jump="#issues" role="button" tabindex="0"'
                 if overall in ("WARN", "FAIL") else "")
    overall_text = {"OK": "全部正常", "WARN": "有提醒", "FAIL": "有异常"}.get(overall, overall)

    css = """
/* 单一样式表：:root 为设计令牌（颜色 / 字号 / 圆角 / 间距 / 阴影），其余规则全部引用 var()。
   亮色主题只需覆写令牌段；改视觉先改令牌，不要散写颜色字面量。 */
:root{--bg:#080b14;--line:rgba(148,163,184,.16);--line-soft:rgba(148,163,184,.08);--line-strong:rgba(148,163,184,.22);--line-hair:rgba(148,163,184,.12);--line-hair-2:rgba(148,163,184,.14);--text:#e5e7eb;--text-strong:#e2e8f0;--text-soft:#cbd5e1;--muted:#94a3b8;--muted-2:#8b9bb0;--green:#34d399;--yellow:#fbbf24;--red:#fb7185;--blue:#60a5fa;--violet:#a78bfa;--ok:var(--green);--warn:var(--yellow);--bad:var(--red);--info:var(--blue);--code-bg:#040711;--code-text:#b6c2d3;--chart-dot-ring:#0f172a;--page-bg:radial-gradient(1100px 600px at 8% -10%,rgba(124,58,237,.20),transparent 55%),radial-gradient(900px 500px at 100% 0,rgba(34,211,238,.10),transparent 48%),radial-gradient(900px 600px at 50% 110%,rgba(59,130,246,.07),transparent 60%),var(--bg);--card-bg:linear-gradient(180deg,rgba(30,41,59,.66),rgba(12,18,32,.9));--panel-bg:linear-gradient(180deg,rgba(17,24,39,.72),rgba(12,18,32,.82));--flat-bg:linear-gradient(180deg,rgba(30,41,59,.72),rgba(15,23,42,.82));--stats-bg:linear-gradient(180deg,rgba(30,41,59,.55),rgba(15,23,42,.6));--expcard-bg:linear-gradient(180deg,rgba(30,41,59,.66),rgba(12,18,32,.88));--today-bg:linear-gradient(180deg,rgba(30,41,59,.62),rgba(15,23,42,.86));--inset-bg:rgba(2,6,23,.32);--inset-bg-soft:rgba(2,6,23,.28);--inset-bg-deep:rgba(2,6,23,.36);--inset-bg-quiet:rgba(2,6,23,.24);--inset-bg-3:rgba(2,6,23,.3);--row-hover:rgba(124,58,237,.08);--row-stripe:rgba(148,163,184,.02);--nav-bg:rgba(8,11,20,.82);--pill-bg:rgba(15,23,42,.7);--selection:rgba(124,58,237,.35);--ok-bg:rgba(52,211,153,.08);--ok-bg-soft:rgba(52,211,153,.1);--ok-line:rgba(52,211,153,.3);--ok-line-soft:rgba(52,211,153,.25);--warn-bg:rgba(251,191,36,.08);--warn-bg-soft:rgba(251,191,36,.1);--warn-line:rgba(251,191,36,.3);--warn-line-soft:rgba(251,191,36,.25);--bad-bg:rgba(251,113,133,.08);--bad-bg-soft:rgba(251,113,133,.1);--bad-line:rgba(251,113,133,.3);--bad-line-soft:rgba(251,113,133,.25);--info-bg:rgba(96,165,250,.08);--info-bg-soft:rgba(96,165,250,.1);--info-line:rgba(96,165,250,.3);--info-line-soft:rgba(96,165,250,.22);--panel:rgba(17,24,39,.78);--panel2:rgba(15,23,42,.9);--fs-micro:9.5px;--fs-tiny:10px;--fs-xs:10.5px;--fs-sm:11px;--fs-sm2:11.5px;--fs-base:12px;--fs-md:12.5px;--fs-lg:13px;--fs-xl:16px;--fs-2xl:17px;--fs-3xl:19px;--fs-4xl:20px;--fs-5xl:22px;--fs-6xl:26px;--fs-7xl:28px;--fs-8xl:30px;--fs-9xl:34px;--r-1:8px;--r-2:9px;--r-3:10px;--r-4:12px;--r-5:14px;--r-6:16px;--r-7:18px;--r-8:20px;--r-pill:999px;--sp-1:4px;--sp-2:6px;--sp-3:8px;--sp-4:10px;--sp-5:12px;--sp-6:14px;--sp-7:16px;--sp-8:18px;--sp-9:20px;--sp-10:24px;--shadow-1:0 10px 28px rgba(0,0,0,.16);--shadow-2:0 16px 38px rgba(0,0,0,.28);--glow-violet:0 0 40px rgba(124,58,237,.35);}
*{box-sizing:border-box}body{margin:0;color:var(--text);font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Microsoft YaHei",sans-serif;min-height:100vh}a{color:inherit}.wrap{margin:0 auto}.hero{display:flex;justify-content:space-between;gap:var(--sp-10)}.brand{display:flex;gap:15px;align-items:center;min-width:0}.brand>div:last-child{flex:1 1 0;min-width:0}.sub{max-width:100%;line-height:1.5}.logo{background:linear-gradient(135deg,#7c3aed,#06b6d4);display:grid;place-items:center;font-weight:800;box-shadow:var(--glow-violet)}h1{letter-spacing:-.6px;margin:0 0 5px;background:linear-gradient(90deg,#fff,#c4b5fd 55%,#67e8f9);-webkit-background-clip:text;background-clip:text;color:transparent}.sub{color:var(--muted);font-size:var(--fs-lg)}.pill{display:inline-flex;align-items:center;gap:7px;padding:var(--sp-3) 13px;border-radius:var(--r-pill);font-weight:700;font-size:var(--fs-lg);border:1px solid var(--line);background:var(--pill-bg)}.pill .dot{width:8px;height:8px;border-radius:50%}.pill.ok{color:var(--green);border-color:var(--ok-line);background:var(--ok-bg)}.pill.ok .dot{background:var(--green);box-shadow:0 0 12px var(--green)}.pill.warn{color:var(--yellow);border-color:var(--warn-line);background:var(--warn-bg)}.pill.warn .dot{background:var(--yellow);box-shadow:0 0 12px var(--yellow)}.pill.bad{color:var(--red);border-color:var(--bad-line);background:var(--bad-bg)}.pill.bad .dot{background:var(--red);box-shadow:0 0 12px var(--red)}.pill.info{color:var(--blue);border-color:var(--info-line);background:var(--info-bg)}.pill.info .dot{background:var(--blue)}.stats{grid-template-columns:repeat(4,minmax(0,1fr))}.stat .k{color:var(--muted)}.stat .v{font-weight:800}.stat .v small{color:var(--muted);font-weight:500}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr))}.card{--accent:var(--blue);border:1px solid var(--line);position:relative;overflow:hidden;transition:transform .2s,border-color .2s}.card:before{content:"";position:absolute;inset:0 0 auto;height:3px;background:var(--accent);opacity:.85}.card-top{display:flex;justify-content:space-between;gap:var(--sp-5);align-items:flex-start}.platform{font-weight:800;letter-spacing:-.2px}.subtle{color:var(--muted);font-size:var(--fs-base);margin-top:var(--sp-1)}.badge{display:inline-flex;align-items:center;border-radius:var(--r-pill);font-weight:700;white-space:nowrap;border:1px solid transparent}.badge.ok{color:var(--green);background:var(--ok-bg-soft);border-color:var(--ok-line-soft)}.badge.warn{color:var(--yellow);background:var(--warn-bg-soft);border-color:var(--warn-line-soft)}.badge.bad{color:var(--red);background:var(--bad-bg-soft);border-color:var(--bad-line-soft)}.badge.info{color:var(--blue);background:var(--info-bg-soft);border-color:var(--info-line-soft)}.credit-row{display:flex;justify-content:space-between;align-items:flex-end;gap:var(--sp-4)}.credit{line-height:1}.expiry-slot{min-height:42px;margin-top:var(--sp-3)}.card-expiry-note{display:flex;flex-wrap:wrap;justify-content:space-between;gap:var(--sp-1) var(--sp-4);margin:0;width:100%;color:var(--yellow);background:var(--warn-bg);border:1px solid rgba(251,191,36,.2);border-radius:var(--r-1);padding:5px var(--sp-3);font-size:var(--fs-xs);line-height:1.35}.card-expiry-note span{white-space:nowrap}.card-expiry-note.is-empty{color:var(--muted);background:rgba(148,163,184,.05);border-color:var(--line-hair)}.windows{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--sp-6);margin-bottom:var(--sp-7)}.window{background:var(--flat-bg);border:1px solid var(--line);border-radius:var(--r-7);padding:17px var(--sp-8);position:relative;overflow:hidden}.window:before{content:"";position:absolute;inset:0 0 auto;height:3px;background:var(--blue)}.window.win7:before{background:var(--red)}.window.win15:before{background:var(--yellow)}.window.win30:before{background:var(--green)}.window span{color:var(--muted);font-size:var(--fs-base);display:block;margin-bottom:var(--sp-3)}.window b{font-size:var(--fs-6xl);font-weight:850;letter-spacing:-.5px}.window small{font-size:var(--fs-tiny);color:var(--muted);margin-left:5px}.expiry-group{background:var(--panel);border:1px solid var(--line);border-radius:var(--r-7);padding:15px var(--sp-7) var(--sp-5);margin-bottom:var(--sp-5)}.expiry-head{display:flex;justify-content:space-between;gap:var(--sp-5);align-items:flex-start;flex-wrap:wrap;margin-bottom:var(--sp-4)}.pack-table{min-width:760px}.pack-table td{padding:9px var(--sp-5)}.pack-table th{padding:9px var(--sp-5)}.pack-table tr.pack-hot td{background:rgba(251,191,36,.045)}.expiry-note{font-size:var(--fs-sm);color:var(--muted);line-height:1.6;margin-top:9px}.log-table td:last-child{max-width:460px}.log-detail{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;line-height:1.55}.runway-summary{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));margin-bottom:var(--sp-4)}.runway-table{width:100%;min-width:820px;table-layout:fixed;font-size:var(--fs-sm2)}.runway-table th{text-align:left}.runway-table th.num{text-align:right}.runway-table th,.runway-table td{padding:9px var(--sp-2)}.runway-table th:nth-child(1){width:14%}.runway-table th:nth-child(2){width:30%}.runway-table th:nth-child(3){width:8%}.runway-table th:nth-child(4){width:9%}.runway-table th:nth-child(5){width:8%}.runway-table th:nth-child(6){width:8%}.runway-table th:nth-child(7){width:8%}.runway-table th:nth-child(8){width:8%}.runway-table th:nth-child(9){width:7%}.runway-table td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}.runway-table th:nth-child(9){text-align:right}.runway-table th.e3,.runway-table td.e3{color:#f43f5e;font-weight:800}.runway-table th.e7,.runway-table td.e7{color:#fb923c;font-weight:700}.runway-table th.e15,.runway-table td.e15{color:var(--yellow);font-weight:700}.runway-table th.e30,.runway-table td.e30{color:var(--blue);font-weight:700}.runway-table th.e3,.runway-table th.e7,.runway-table th.e15,.runway-table th.e30{opacity:.82}.runway-table td.e3.is-zero,.runway-table td.e7.is-zero,.runway-table td.e15.is-zero,.runway-table td.e30.is-zero{color:var(--muted);font-weight:600}.runway-table td.runway-hint{text-align:right;white-space:nowrap;min-width:0}.runway-hint.ok{color:var(--green);font-weight:700}.runway-hint.warn{color:var(--yellow);font-weight:700}.runway-hint.muted{color:var(--muted)}.runway-table .total-row td{border-top:1px solid var(--line-strong);background:rgba(124,58,237,.05);font-weight:700}.runway-table tr.muted td{color:var(--muted)}.runway-table .mini-runway{min-width:0}.runway-table .mini-runway-top{display:flex;align-items:baseline;justify-content:space-between;gap:var(--sp-3);margin-bottom:var(--sp-1);line-height:1.2}.runway-table .mini-runway-days{font-size:var(--fs-lg);font-weight:700;color:var(--yellow);white-space:nowrap;font-variant-numeric:tabular-nums}.runway-table .tone-red .mini-runway-days{color:var(--red)}.runway-table .tone-yellow .mini-runway-days{color:var(--yellow)}.runway-table .tone-blue .mini-runway-days{color:var(--blue)}.runway-table .mini-runway-sub{font-size:var(--fs-sm);color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.runway-table .mini-track{position:relative;height:9px;border-radius:var(--r-pill);overflow:hidden;background:linear-gradient(90deg,rgba(251,113,133,.10) 0 20%,rgba(251,191,36,.10) 20% 42.86%,rgba(96,165,250,.10) 42.86% 100%);box-shadow:inset 0 0 0 1px var(--line)}.runway-table .mini-fill{position:absolute;inset:0 auto 0 0;border-radius:var(--r-pill);background:var(--yellow)}.runway-table .tone-red .mini-fill{background:var(--red)}.runway-table .tone-yellow .mini-fill{background:var(--yellow)}.runway-table .tone-blue .mini-fill{background:var(--blue)}.runway-table .mini-expiry{position:absolute;top:0;bottom:0;width:0;border-left:1px dashed var(--blue)}.runway-table .mini-tick{position:absolute;top:0;bottom:0;width:1px;background:var(--line)}.runway-table .mini-empty{color:var(--muted)}.runway-table-note{font-size:var(--fs-sm);color:var(--muted);line-height:1.5;margin-top:var(--sp-3)}.expiry-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:var(--sp-5)}.expiry-cards>*{min-width:0}.exp-card{position:relative;background:var(--expcard-bg);border:1px solid var(--line);border-radius:var(--r-6);padding:13px 15px 9px;overflow:hidden}.exp-card:before{content:"";position:absolute;inset:0 0 auto;height:2px;background:linear-gradient(90deg,var(--accent),transparent 72%)}.exp-head{display:flex;justify-content:space-between;align-items:flex-start;gap:var(--sp-4)}.exp-title{display:flex;align-items:center;gap:7px;font-size:var(--fs-md);min-width:0}.exp-title b{font-weight:750}.exp-title small{color:var(--muted);font-size:var(--fs-xs);font-weight:500;white-space:nowrap}.exp-dot{width:7px;height:7px;border-radius:var(--r-pill);background:var(--accent);box-shadow:0 0 9px var(--accent);flex:none}.exp-total{text-align:right;line-height:1.15;flex:none}.exp-total b{display:block;font-size:var(--fs-3xl);font-weight:850;letter-spacing:-.4px;font-variant-numeric:tabular-nums}.exp-total small{color:var(--muted);font-size:var(--fs-tiny)}.exp-chips{display:flex;flex-wrap:wrap;gap:var(--sp-2);margin:var(--sp-4) 0 2px}.exp-chip{display:inline-flex;align-items:center;gap:var(--sp-2);border:1px solid var(--line-hair-2);border-left:2px solid var(--tone);border-radius:var(--r-1);padding:3px 9px;font-size:var(--fs-xs);color:var(--muted);background:var(--inset-bg-deep);white-space:nowrap;font-variant-numeric:tabular-nums}.exp-chip b{color:var(--text-strong);font-weight:700}.exp-chip i{font-style:normal;color:var(--tone);font-weight:750}.exp-chip em{font-style:normal;color:var(--muted);font-size:var(--fs-tiny);opacity:.9}.exp-chip.is-more{border-left-color:rgba(148,163,184,.35)}.exp-chip.is-more i{color:var(--text-soft)}.exp-chart{margin-top:var(--sp-1);min-width:0}.exp-chart svg{width:100%;max-width:100%;height:auto;display:block}.exp-foot{display:flex;flex-wrap:wrap;gap:var(--sp-4);color:var(--muted);font-size:var(--fs-tiny);margin-top:var(--sp-2)}
@media(max-width:900px){.runway-summary{grid-template-columns:repeat(2,1fr)}}
@media(max-width:520px){.runway-summary{grid-template-columns:1fr}}
.trend-grid{display:grid;grid-template-columns:1fr 1fr;gap:var(--sp-5);align-items:stretch}.trend-grid .span-2{grid-column:1 / -1}.pbal-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:var(--sp-4);margin-top:var(--sp-3)}.pbal{background:var(--inset-bg-3);border:1px solid var(--line-hair);border-radius:var(--r-4);padding:9px 11px}.pbal-head{display:flex;align-items:center;gap:var(--sp-2);font-size:var(--fs-sm);color:var(--muted);white-space:nowrap}.pbal-head b{margin-left:auto;color:var(--text-strong);font-size:var(--fs-md);font-weight:750;font-variant-numeric:tabular-nums}.pbal-dot{width:6px;height:6px;border-radius:99px;background:var(--accent);flex:none;box-shadow:0 0 7px var(--accent)}.pbal svg{display:block;width:100%;height:auto;margin-top:var(--sp-1)}.pbal-foot{font-size:var(--fs-tiny);color:var(--muted);margin-top:3px;font-variant-numeric:tabular-nums}.chart-card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r-7);padding:var(--sp-6) var(--sp-7);overflow:hidden;display:flex;flex-direction:column;height:100%}.chart-card svg{display:block;width:100%;height:auto;margin-top:var(--sp-1)}.chart-title{font-size:var(--fs-lg);font-weight:700;color:var(--text)}.chart-sub{font-size:var(--fs-xs);color:var(--muted);margin-top:2px}.chart-empty{font-size:var(--fs-sm);color:var(--muted);padding:var(--sp-9) 0}.chart-legend{display:flex;gap:var(--sp-4);flex-wrap:wrap;font-size:var(--fs-tiny);color:var(--muted);margin-top:var(--sp-1)}.chart-legend span{display:inline-flex;align-items:center;gap:5px}.today-usage{margin-top:var(--sp-6);border:1px solid var(--line);border-radius:var(--r-7);background:var(--today-bg);padding:var(--sp-6) var(--sp-7);box-shadow:inset 0 1px 0 rgba(255,255,255,.03)}.today-head{display:flex;justify-content:space-between;align-items:flex-start;gap:var(--sp-7);flex-wrap:wrap}.today-heading{min-width:0}.today-title{font-size:var(--fs-lg);font-weight:700;color:var(--text);letter-spacing:.2px}.today-sub{font-size:var(--fs-xs);color:var(--muted);margin-top:3px;line-height:1.5}.today-kpis{display:flex;gap:var(--sp-3);flex-wrap:wrap}.today-kpi{min-width:92px;padding:7px 11px var(--sp-3);border:1px solid var(--line-hair-2);border-radius:var(--r-4);background:var(--inset-bg-soft);text-align:right}.today-kpi span{display:block;font-size:var(--fs-tiny);color:var(--muted);margin-bottom:3px}.today-kpi b{display:block;font-size:var(--fs-xl);font-weight:800;letter-spacing:-.2px;font-variant-numeric:tabular-nums;line-height:1.15}.today-kpi-net{min-width:108px;border-color:var(--line-strong)}.today-kpi-net.is-pos{background:linear-gradient(180deg,rgba(74,222,128,.12),var(--inset-bg-3));border-color:rgba(74,222,128,.32)}.today-kpi-net.is-neg{background:linear-gradient(180deg,rgba(248,113,113,.12),var(--inset-bg-3));border-color:rgba(248,113,113,.32)}.today-table{margin-top:var(--sp-5);border-top:1px solid var(--line-hair-2);overflow-x:auto}.today-row{display:flex;align-items:center;gap:var(--sp-5);padding:var(--sp-3) var(--sp-1);border-bottom:1px solid rgba(148,163,184,.07);font-size:var(--fs-sm2);color:var(--muted);min-width:560px}.today-row:hover{background:rgba(148,163,184,.04)}.today-row-head{padding-top:7px;padding-bottom:var(--sp-2);font-size:var(--fs-tiny);border-bottom:1px solid var(--line)}.today-row-head:hover{background:none}.today-row-head .today-name{font-weight:500;font-size:var(--fs-tiny);color:var(--muted)}.today-row-head .today-bar{background:none}.today-name{display:flex;align-items:center;gap:var(--sp-3);flex:0 0 150px;min-width:0;color:var(--text);font-size:var(--fs-base);font-weight:600}.today-name span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.today-usage+.today-usage{margin-top:var(--sp-5)}.today-name-stacked{flex-direction:column;align-items:flex-start;gap:1px}.today-name-main{display:flex;align-items:center;gap:var(--sp-3);min-width:0}.today-name-stacked small{font-size:9px;color:var(--muted);font-weight:500;white-space:nowrap}.today-bar{position:relative;display:block;flex:1 1 auto;min-width:70px;height:6px;margin:0 var(--sp-1);border-radius:99px;background:var(--line-soft)}.today-bar-zero{position:absolute;left:50%;top:-2px;bottom:-2px;width:1px;background:rgba(148,163,184,.28)}.today-bar-fill{position:absolute;top:0;bottom:0;border-radius:99px}.today-bar-fill.is-pos{background:linear-gradient(90deg,rgba(74,222,128,.3),#4ade80);box-shadow:0 0 8px rgba(74,222,128,.25)}.today-bar-fill.is-neg{background:linear-gradient(270deg,rgba(248,113,113,.3),#f87171);box-shadow:0 0 8px rgba(248,113,113,.25)}.today-metrics{display:grid;grid-template-columns:repeat(3,96px);gap:var(--sp-2);align-items:center;flex:0 0 auto}.today-metrics>span{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}.today-row-head .today-metrics>span{color:var(--muted);font-size:var(--fs-tiny)}.today-row-head .today-metrics>span:last-child{padding-right:var(--sp-2)}.today-row-total{margin-top:var(--sp-1);padding:9px var(--sp-1);border-bottom:0;border-radius:var(--r-3);background:linear-gradient(90deg,rgba(124,58,237,.09),var(--inset-bg-quiet));color:var(--text);font-weight:700}.today-row-total:hover{background:linear-gradient(90deg,rgba(124,58,237,.12),var(--inset-bg-quiet))}.today-row-total .today-name{font-weight:700}.today-row-total .today-bar{background:none}.today-pill{display:inline-block;min-width:64px;padding:2px var(--sp-2) 2px var(--sp-3);border-radius:var(--r-pill);font-weight:700;font-size:var(--fs-sm);line-height:1.5;text-align:right}.today-pill.today-pos{background:rgba(74,222,128,.12);color:#4ade80}.today-pill.today-neg{background:rgba(248,113,113,.12);color:#f87171}.today-pill.today-empty{background:rgba(148,163,184,.1);color:var(--muted);font-weight:500}.today-pos{color:#4ade80}.today-neg{color:#f87171}.today-empty{color:var(--muted)}.today-foot{margin-top:var(--sp-3);font-size:var(--fs-tiny);color:var(--muted);text-align:right}.today-dot{display:inline-block;width:7px;height:7px;border-radius:50%;flex:none}
@media(max-width:720px){.today-bar{display:none}.today-row{min-width:0}.today-name{flex:0 0 112px}.today-metrics{grid-template-columns:repeat(3,minmax(58px,1fr));flex:1 1 auto;min-width:0}.today-kpis{width:100%}.today-kpi{flex:1 1 0;min-width:0}.today-foot{text-align:left}}
.legend-dot{display:inline-block;width:8px;height:8px;border-radius:2px}
@media(max-width:900px){.trend-grid{grid-template-columns:1fr}}
.quant-summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--sp-5);margin-bottom:var(--sp-4)}.quant-head{display:grid;grid-template-columns:minmax(220px,.9fr) minmax(320px,1.7fr);gap:var(--sp-10);align-items:center;background:var(--flat-bg);border:1px solid var(--line);border-radius:var(--r-7);padding:var(--sp-7) var(--sp-8);margin-bottom:var(--sp-5)}.quant-total .k{color:var(--muted);font-size:var(--fs-sm);margin-bottom:7px}.quant-total .v{font-size:var(--fs-7xl);font-weight:850;letter-spacing:-.6px;line-height:1.15}.quant-total .s{color:var(--muted);font-size:var(--fs-xs);margin-top:var(--sp-2);line-height:1.5}.quant-mix{min-width:0}.quant-mix-top{display:flex;justify-content:space-between;gap:var(--sp-5);font-size:var(--fs-xs);color:var(--muted);margin-bottom:var(--sp-3)}.quant-bar{display:flex;height:10px;border-radius:var(--r-pill);overflow:hidden;background:var(--line-hair);box-shadow:inset 0 0 0 1px var(--line)}.quant-seg{height:100%;min-width:2px}.quant-seg+.quant-seg{box-shadow:inset 1px 0 0 rgba(8,11,20,.7)}.quant-empty{display:flex;align-items:center;padding:0 var(--sp-4);font-size:var(--fs-xs);color:var(--muted)}.quant-dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:7px;vertical-align:1px}.quant-legend{display:flex;flex-wrap:wrap;gap:5px var(--sp-6);margin-top:9px;font-size:var(--fs-xs);color:var(--muted)}.quant-legend-item{display:inline-flex;align-items:center;white-space:nowrap}.quant-legend i{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:5px}.qstat{background:var(--flat-bg);border:1px solid var(--line)}.qstat .k{color:var(--muted);font-size:var(--fs-sm);margin-bottom:7px}.qstat .v{font-weight:800;letter-spacing:-.4px;line-height:1.2}.qstat .v small{font-size:var(--fs-sm);color:var(--muted);font-weight:500;letter-spacing:0}.qstat .s{color:var(--muted);font-size:var(--fs-xs);margin-top:var(--sp-2);line-height:1.5}.quant-table{width:100%;min-width:760px;table-layout:fixed}.quant-table th{padding:var(--sp-4) var(--sp-5)}.quant-table th:not(:first-child){text-align:right}.quant-table th:nth-child(1){width:22%}.quant-table th:nth-child(2){width:20%}.quant-table th:nth-child(3){width:22%}.quant-table th:nth-child(4){width:36%}.quant-table td{padding:9px var(--sp-5)}.quant-table td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}.quant-table .total-row td{border-top:1px solid var(--line-strong);background:rgba(124,58,237,.05);font-weight:700}.quant-table tr.muted td{color:var(--muted)}.quant-note{font-size:var(--fs-sm);color:var(--muted);line-height:1.65;margin-top:9px}.quant-note.is-stale{color:var(--yellow);border:1px solid var(--warn-line-soft);background:rgba(251,191,36,.06);border-radius:var(--r-1);padding:var(--sp-2) 9px}.quant-src{margin-top:var(--sp-5);border:1px solid var(--line);border-radius:var(--r-4);background:var(--inset-bg-quiet);overflow:hidden}.quant-src summary{list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:7px;padding:9px var(--sp-5);font-size:var(--fs-sm);color:var(--muted);user-select:none}.quant-src summary::-webkit-details-marker{display:none}.quant-src summary:before{content:"+";font-family:monospace;color:var(--blue);font-weight:700}.quant-src[open] summary:before{content:"−"}.quant-src[open] summary{color:var(--text);border-bottom:1px solid var(--line)}.quant-src-body{padding:var(--sp-5) var(--sp-6);color:var(--muted);font-size:var(--fs-sm);line-height:1.7}.quant-src-body p{margin:0 0 var(--sp-3)}.quant-src-body p:last-child{margin-bottom:0}.quant-src-body ul{margin:0 0 var(--sp-3);padding-left:var(--sp-8)}.quant-src-body li{margin:5px 0}.quant-src-body a{color:var(--blue);text-decoration:none}.quant-src-body a:hover{text-decoration:underline}.quant-src-body code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:var(--fs-xs);color:var(--text-soft)}
@media(max-width:900px){.quant-summary{grid-template-columns:repeat(2,1fr)}.quant-head{grid-template-columns:1fr;gap:var(--sp-6)}}
@media(max-width:520px){.quant-summary{grid-template-columns:1fr}}
.meter{height:7px;border-radius:99px;background:var(--line-hair-2);overflow:hidden;margin:var(--sp-6) 0 2px}.meter span{display:block;height:100%;border-radius:99px;box-shadow:0 0 18px color-mix(in srgb,var(--accent),transparent 40%)}.facts{display:grid;grid-template-columns:repeat(2,1fr)}.facts div{border:1px solid var(--line-hair)}.facts span{display:block;color:var(--muted)}.facts b{font-weight:650;word-break:break-word}.divider{height:1px;background:var(--line);margin:var(--sp-6) 0 var(--sp-4)}.line{display:flex;justify-content:space-between;gap:var(--sp-5);color:var(--muted)}.line b{color:var(--text-soft);font-weight:600;text-align:right;max-width:66%;word-break:break-word}.note{font-size:var(--fs-sm);color:var(--muted);background:rgba(148,163,184,.06);border:1px dashed rgba(148,163,184,.18);padding:7px 9px;border-radius:var(--r-2);margin-top:var(--sp-4)}.dot-inline{font-size:var(--fs-tiny);font-weight:700;margin-left:5px}.dot-inline.ok{color:var(--green)}.dot-inline.muted{color:var(--muted)}.panel{border:1px solid var(--line)}.table-wrap{overflow-x:auto;border:1px solid var(--line);background:var(--inset-bg-soft)}table{width:100%;border-collapse:collapse;min-width:760px}th{text-align:left;color:var(--muted);font-weight:700;background:rgba(15,23,42,.85);border-bottom:1px solid var(--line);white-space:nowrap}td{border-bottom:1px solid var(--line-soft);vertical-align:top}tr:last-child td{border-bottom:0}td.muted{color:var(--muted)}.life{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr))}.mini{border:1px solid var(--line);display:flex;flex-direction:column;gap:7px}.mini span{font-size:var(--fs-base);color:var(--text);font-weight:700}.mini small{font-size:var(--fs-sm);color:var(--muted);line-height:1.5}.issues{list-style:none;padding:0;margin:0;display:flex;flex-direction:row;flex-wrap:wrap}.issues li{font-size:var(--fs-base);color:var(--muted);line-height:1.6}.issues b{color:var(--text-strong)}.footer{margin-top:30px;padding-top:17px;border-top:1px solid var(--line);display:flex;justify-content:space-between;color:var(--muted);flex-wrap:wrap}.diag{margin-top:22px;border:1px solid var(--line);border-radius:var(--r-5);background:var(--inset-bg);overflow:hidden}.diag summary{list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:7px;color:var(--muted);user-select:none}.diag summary::-webkit-details-marker{display:none}.diag summary:before{content:"+";font-family:monospace;color:var(--blue);font-weight:700}.diag[open] summary:before{content:"−"}.diag[open] summary{color:var(--text);border-bottom:1px solid var(--line)}.diag-body{padding:var(--sp-5) var(--sp-6) var(--sp-6)}.notes-body h3{font-size:var(--fs-sm2);color:var(--text);margin:0 0 5px}.notes-body p{font-size:var(--fs-sm);color:var(--muted);line-height:1.7;margin:0 0 var(--sp-5)}.notes-body p:last-child{margin-bottom:0}.diag-bar{display:flex;justify-content:space-between;gap:var(--sp-5);align-items:center;margin-bottom:9px;font-size:var(--fs-xs);color:var(--muted);flex-wrap:wrap}.diag-copy{background:var(--info-bg-soft);border:1px solid rgba(96,165,250,.25);color:var(--blue);border-radius:var(--r-1);padding:5px 9px;font-size:var(--fs-sm);cursor:pointer;font-family:inherit}.diag-copy:hover{background:rgba(96,165,250,.18)}#diag-text{margin:0;padding:13px;background:var(--code-bg);border:1px solid var(--line);border-radius:var(--r-3);color:var(--code-text);font-family:ui-monospace,SFMono-Regular,Consolas,"Cascadia Mono","Microsoft YaHei",monospace;font-size:var(--fs-xs);line-height:1.65;white-space:pre-wrap;word-break:break-word;max-height:520px;overflow:auto}
@media(max-width:900px){.hero{flex-direction:column}.grid{grid-template-columns:1fr}}
@media(max-width:520px){.credit{font-size:var(--fs-7xl)}}
html{scroll-behavior:smooth}body{background:var(--page-bg);-webkit-font-smoothing:antialiased}.wrap{max-width:1400px;padding:30px 26px 56px}.hero{margin-bottom:var(--sp-9)}.hero{align-items:center}.hero-side{display:flex;flex-direction:column;align-items:flex-end;gap:var(--sp-3)}.hero-time{text-align:right}.hero-note{max-width:380px;text-align:right;line-height:1.55;font-size:var(--fs-sm2);line-height:1.6}.logo{width:48px;height:48px;border-radius:var(--r-5);font-size:var(--fs-5xl)}h1{font-size:var(--fs-7xl);margin-bottom:var(--sp-1)}.stats{display:flex;gap:0;margin-bottom:var(--sp-8);padding:0;overflow:hidden;border:1px solid var(--line);border-radius:var(--r-6);background:var(--stats-bg)}.stat{flex:1 1 0;min-width:0;padding:var(--sp-5) var(--sp-7);border:0;border-radius:0;background:none}.stat+.stat{border-left:1px solid var(--line)}.stat .k{font-size:var(--fs-sm);margin-bottom:var(--sp-1)}.stat .v{font-size:var(--fs-4xl);letter-spacing:-.3px;font-variant-numeric:tabular-nums}.stat .v small{font-size:var(--fs-sm)}.section-nav{position:sticky;top:0;z-index:30;display:flex;gap:var(--sp-1);margin:0 -2px var(--sp-9);padding:var(--sp-3) 2px;overflow-x:auto;background:var(--nav-bg);border-top:1px solid rgba(148,163,184,.07);border-bottom:1px solid rgba(148,163,184,.1);backdrop-filter:blur(14px);scrollbar-width:none}.section-nav::-webkit-scrollbar{display:none}.section-nav a{flex:none;padding:var(--sp-2) var(--sp-5);border-radius:var(--r-pill);color:var(--muted);font-size:var(--fs-sm2);font-weight:650;text-decoration:none;transition:background .18s,color .18s}.section-nav a:hover{color:var(--text);background:rgba(148,163,184,.1)}.section-nav a:focus-visible{outline:2px solid var(--blue);outline-offset:2px}.section{margin-top:30px;scroll-margin-top:64px}.grid{scroll-margin-top:64px;gap:13px}.section h2{display:flex;align-items:center;gap:9px;font-size:var(--fs-2xl);font-weight:800;letter-spacing:.1px;margin:0 0 13px}.section h2:before{content:"";width:3px;height:15px;border-radius:2px;background:linear-gradient(180deg,var(--violet),var(--blue));box-shadow:0 0 10px rgba(167,139,250,.35)}.section-fold>summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:var(--sp-4);user-select:none}.section-fold>summary::-webkit-details-marker{display:none}.section-fold>summary h2{margin:0}.section-fold .fold-toggle{font-size:var(--fs-sm);font-weight:650;color:var(--muted);border:1px solid var(--line);border-radius:var(--r-pill);padding:2px 9px}.section-fold .fold-toggle:before{content:"展开"}.section-fold[open] .fold-toggle:before{content:"收起"}.section-fold>summary:hover h2,.section-fold>summary:hover .fold-toggle{color:#fff}.section-fold>.fold-body{margin-top:13px}.card{padding:var(--sp-8) var(--sp-8) 15px;border-radius:var(--r-7);background:var(--card-bg);box-shadow:var(--shadow-1)}.card:hover{transform:translateY(-3px);border-color:rgba(148,163,184,.32);box-shadow:var(--shadow-2)}.platform{font-size:var(--fs-2xl)}.credit{font-size:var(--fs-9xl);font-weight:800;letter-spacing:-1.2px}.credit-row{margin-top:var(--sp-7)}.facts{margin-top:13px;gap:7px}.facts div{padding:var(--sp-3) 9px;border-radius:var(--r-3);background:var(--inset-bg)}.facts span{font-size:var(--fs-micro);margin-bottom:3px}.facts b{font-size:var(--fs-md)}.line{font-size:var(--fs-sm2);margin:var(--sp-2) 0}.badge{padding:3px 9px;font-size:var(--fs-xs);letter-spacing:.02em}.panel{padding:15px var(--sp-7);border-radius:var(--r-6);background:var(--panel-bg)}.qstat{padding:13px var(--sp-6);border-radius:var(--r-5)}.qstat .v{font-size:var(--fs-6xl)}.runway-summary{gap:var(--sp-4)}table{font-size:var(--fs-md)}th{padding:var(--sp-4) var(--sp-5);font-size:var(--fs-xs);letter-spacing:.03em}td{padding:var(--sp-4) var(--sp-5)}table td{white-space:nowrap}table td:last-child{white-space:normal}tbody tr:nth-child(even){background:var(--row-stripe)}tbody tr:hover{background:var(--row-hover)}.table-wrap{border-radius:var(--r-5)}.life{gap:var(--sp-5)}.mini{padding:13px var(--sp-6);border-radius:var(--r-4);background:var(--inset-bg)}.mini .badge{align-self:flex-start}.issues{gap:var(--sp-3)}.issues li{flex:0 1 auto;padding:var(--sp-3) 11px;border:1px solid var(--line-soft);border-radius:var(--r-3);background:var(--inset-bg-quiet)}.issues .badge{margin-right:var(--sp-2)}.footer{flex-direction:column;gap:var(--sp-2);font-size:var(--fs-base);line-height:1.7}.diag summary{padding:var(--sp-4) 13px;font-size:var(--fs-sm)}footer, .footer{color:var(--muted-2)}::selection{background:var(--selection)}a:focus-visible,button:focus-visible,summary:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
@media(max-width:900px){.wrap{padding:22px var(--sp-7) 40px}.hero{align-items:stretch}.stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.stat+.stat{border-left:0}.stat:nth-child(even){border-left:1px solid var(--line)}.stat:nth-child(n+3){border-top:1px solid var(--line)}.hero-side{flex-direction:row;align-items:center;justify-content:flex-start;flex-wrap:wrap;gap:var(--sp-4)}.hero-time{text-align:left}.hero-note{text-align:left;max-width:100%}.section-nav{margin-left:-16px;margin-right:-16px;padding-left:var(--sp-7);padding-right:var(--sp-7)}}
@media(max-width:520px){.stats{grid-template-columns:repeat(2,minmax(0,1fr))}.stat{padding:var(--sp-4) var(--sp-5)}.stat .v{font-size:18px}.section h2{font-size:var(--fs-xl)}}
@media(max-width:560px){.card-expiry-note{justify-content:flex-start;gap:2px var(--sp-3)}.card-expiry-note span{white-space:normal}}
@media(max-width:760px){.expiry-cards{grid-template-columns:1fr}}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important;scroll-behavior:auto!important}}
"""

    # ---- 亮色主题：只覆写令牌 + 少量需要换色的结构性规则（暗色为默认） ----
    _light_rules = """
:root[data-theme="light"]{--bg:#f7f8fa;--line:rgba(15,23,42,.11);--line-soft:rgba(15,23,42,.06);--line-strong:rgba(15,23,42,.18);--line-hair:rgba(15,23,42,.08);--line-hair-2:rgba(15,23,42,.1);--text:#111827;--text-strong:#0f172a;--text-soft:#334155;--muted:#566175;--muted-2:#5d6a7d;--green:#047857;--yellow:#a16207;--red:#be123c;--blue:#1d4ed8;--violet:#6d28d9;--ok:var(--green);--warn:var(--yellow);--bad:var(--red);--info:var(--blue);--code-bg:#f8fafc;--code-text:#334155;--chart-dot-ring:#ffffff;--page-bg:radial-gradient(1100px 600px at 8% -10%,rgba(124,58,237,.055),transparent 55%),radial-gradient(900px 500px at 100% 0,rgba(6,182,212,.05),transparent 48%),radial-gradient(900px 600px at 50% 110%,rgba(59,130,246,.035),transparent 60%),var(--bg);--card-bg:linear-gradient(180deg,#ffffff,#fdfdfe);--panel-bg:#ffffff;--flat-bg:linear-gradient(180deg,#ffffff,#fbfcfe);--stats-bg:#ffffff;--expcard-bg:linear-gradient(180deg,#ffffff,#fcfdff);--today-bg:linear-gradient(180deg,#ffffff,#fbfcfe);--inset-bg:rgba(15,23,42,.035);--inset-bg-soft:rgba(15,23,42,.03);--inset-bg-deep:rgba(15,23,42,.045);--inset-bg-quiet:rgba(15,23,42,.025);--inset-bg-3:rgba(15,23,42,.035);--row-hover:rgba(29,78,216,.05);--row-stripe:#fafbfd;--nav-bg:rgba(247,248,250,.92);--pill-bg:rgba(255,255,255,.9);--selection:rgba(124,58,237,.14);--ok-bg:rgba(4,120,87,.07);--ok-bg-soft:rgba(4,120,87,.09);--ok-line:rgba(4,120,87,.28);--ok-line-soft:rgba(4,120,87,.22);--warn-bg:rgba(161,98,7,.07);--warn-bg-soft:rgba(161,98,7,.09);--warn-line:rgba(161,98,7,.28);--warn-line-soft:rgba(161,98,7,.22);--bad-bg:rgba(190,18,60,.06);--bad-bg-soft:rgba(190,18,60,.08);--bad-line:rgba(190,18,60,.26);--bad-line-soft:rgba(190,18,60,.2);--info-bg:rgba(29,78,216,.06);--info-bg-soft:rgba(29,78,216,.08);--info-line:rgba(29,78,216,.26);--info-line-soft:rgba(29,78,216,.18);--shadow-1:0 1px 2px rgba(15,23,42,.04),0 8px 22px rgba(15,23,42,.05);--shadow-2:0 2px 4px rgba(15,23,42,.05),0 14px 32px rgba(15,23,42,.1);--glow-violet:0 0 24px rgba(124,58,237,.16);--panel:rgba(255,255,255,.9);--panel2:rgba(255,255,255,.95)}
:root[data-theme="light"] h1{background:linear-gradient(90deg,#0f172a,#6d28d9 55%,#0e7490);-webkit-background-clip:text;background-clip:text;color:transparent}
:root[data-theme="light"] th{background:#f8f9fb}
:root[data-theme="light"] .section-nav a:hover{background:rgba(15,23,42,.05)}
:root[data-theme="light"] .today-row:hover{background:rgba(15,23,42,.03)}
:root[data-theme="light"] .meter{background:rgba(15,23,42,.08)}
:root[data-theme="light"] .today-bar{background:rgba(15,23,42,.07)}
:root[data-theme="light"] .today-kpi{background:rgba(15,23,42,.03)}
:root[data-theme="light"] .today-row-total{background:linear-gradient(90deg,rgba(29,78,216,.06),rgba(15,23,42,.03))}
:root[data-theme="light"] .today-row-total:hover{background:linear-gradient(90deg,rgba(29,78,216,.09),rgba(15,23,42,.045))}
:root[data-theme="light"] .facts div{background:rgba(15,23,42,.03);border-color:rgba(15,23,42,.07)}
:root[data-theme="light"] .today-pos{color:#047857}
:root[data-theme="light"] .today-neg{color:#be123c}
:root[data-theme="light"] .today-pill.today-pos{background:rgba(4,120,87,.1);color:#047857}
:root[data-theme="light"] .today-pill.today-neg{background:rgba(190,18,60,.1);color:#be123c}
:root[data-theme="light"] .today-bar-fill.is-pos{background:linear-gradient(90deg,rgba(4,120,87,.25),#059669);box-shadow:0 0 8px rgba(4,120,87,.2)}
:root[data-theme="light"] .today-bar-fill.is-neg{background:linear-gradient(270deg,rgba(190,18,60,.25),#e11d48);box-shadow:0 0 8px rgba(190,18,60,.2)}
:root[data-theme="light"] .runway-table th.e3,:root[data-theme="light"] .runway-table td.e3{color:#be123c}
:root[data-theme="light"] .runway-table th.e7,:root[data-theme="light"] .runway-table td.e7{color:#c2410c}
:root[data-theme="light"] .runway-table th.e15,:root[data-theme="light"] .runway-table td.e15{color:#a16207}
:root[data-theme="light"] .runway-table th.e30,:root[data-theme="light"] .runway-table td.e30{color:#1d4ed8}
:root[data-theme="light"] .exp-chip{border-left-color:color-mix(in srgb,var(--tone),#000 25%)}
:root[data-theme="light"] .exp-chip i{color:color-mix(in srgb,var(--tone),#000 25%)}
:root[data-theme="light"] .card:hover{border-color:rgba(15,23,42,.18)}
:root[data-theme="light"] .card-expiry-note{color:#a16207;background:rgba(161,98,7,.08);border-color:rgba(161,98,7,.22)}
:root[data-theme="light"] .note{background:rgba(15,23,42,.04);border-color:rgba(15,23,42,.16)}
:root[data-theme="light"] .issues li{background:rgba(15,23,42,.03)}
"""
    _auto_rules = _light_rules.replace(':root[data-theme="light"]', ':root:not([data-theme])')
    css = (css + _light_rules
           + "@media (prefers-color-scheme: light){" + _auto_rules + "}")
    css += """
.theme-switch{display:inline-flex;gap:2px;padding:2px;border:1px solid var(--line);border-radius:var(--r-pill);background:var(--pill-bg)}
.hero-actions{display:flex;align-items:center;gap:var(--sp-3);flex-wrap:wrap;justify-content:flex-end}
.theme-switch button{appearance:none;border:0;background:none;color:var(--muted);font:inherit;font-size:var(--fs-sm2);font-weight:650;line-height:1.5;padding:3px 9px;border-radius:var(--r-pill);cursor:pointer}
.theme-switch button:hover{color:var(--text)}
.theme-switch button[aria-pressed="true"]{background:rgba(148,163,184,.16);color:var(--text)}
/* ---- 图表交互：共享 tooltip + 同列高亮 + 折线十字线 ---- */
.chart-tip{position:fixed;z-index:80;pointer-events:none;max-width:300px;padding:6px 9px;border-radius:8px;background:var(--tip-bg);color:var(--tip-text);border:1px solid var(--tip-line);font-size:12px;line-height:1.5;box-shadow:0 8px 24px rgba(0,0,0,.28);opacity:0;transition:opacity 90ms ease}
.chart-tip.is-on{opacity:1}
.tip-target{cursor:pointer}
.tip-target:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
.chart-card svg.has-hot rect.tip-target:not(.is-hot){opacity:.3}
.chart-card svg rect.tip-target.is-hot{opacity:1}
.tip-cursor{stroke:var(--muted);stroke-width:1;stroke-dasharray:3 3;opacity:.55;pointer-events:none}
"""
    css += """
:root{--tip-bg:rgba(15,23,42,.96);--tip-text:#e5e7eb;--tip-line:rgba(148,163,184,.24)}
:root[data-theme="light"]{--tip-bg:#ffffff;--tip-text:#111827;--tip-line:rgba(15,23,42,.14)}
"""
    css += """
/* ---- 导航 / 联动 / 返回顶部 ---- */
.section-nav a.is-active{color:var(--text);background:rgba(148,163,184,.16)}
[data-platform].is-linked{outline:1px solid color-mix(in srgb,var(--accent,var(--blue)),transparent 40%);outline-offset:2px}
tr[data-platform].is-linked td{background:var(--row-hover)}
.to-top{position:fixed;right:18px;bottom:18px;z-index:60;width:38px;height:38px;border-radius:50%;border:1px solid var(--line);background:var(--pill-bg);color:var(--muted);font-size:16px;line-height:1;cursor:pointer;display:none;align-items:center;justify-content:center;box-shadow:var(--shadow-1)}
.to-top.is-on{display:flex}
.to-top:hover{color:var(--text);border-color:var(--line-strong)}
.pill[data-jump]{cursor:pointer}
.flash{animation:spotflash 1.1s ease 1}
@keyframes spotflash{0%,100%{background:transparent}35%{background:rgba(96,165,250,.16)}}
/* ---- 移动端：跑道表卡片化（纯 CSS，不改 DOM 结构） ---- */
@media(max-width:640px){
  .runway-table{display:block;min-width:0;width:100%;font-size:var(--fs-base)}
  .runway-table thead{display:none}
  .runway-table tbody{display:block}
  .runway-table tr{display:block;border:1px solid var(--line);border-radius:var(--r-4);padding:var(--sp-3) var(--sp-4);margin-bottom:var(--sp-3);background:var(--inset-bg-quiet)}
  .runway-table td{display:grid;grid-template-columns:72px minmax(0,1fr);gap:var(--sp-3);align-items:center;border:0;padding:3px 0;white-space:normal;text-align:right}
  .runway-table td:before{content:attr(data-label);color:var(--muted);font-weight:600;font-size:var(--fs-sm);text-align:left}
  .runway-table tr.total-row{background:var(--row-hover)}
  .runway-table .total-row td{background:none}
}
/* ---- 打印：强制亮色、去掉交互元素、避免卡片被切断 ---- */
@media print{
  .section-nav,.theme-switch,.to-top,.diag,.footer,.chart-tip{display:none!important}
  .card,.chart-card,.exp-card,.window,.qstat,.panel,.mini,.today-usage,.expiry-group{break-inside:avoid;page-break-inside:avoid;box-shadow:none}
  .wrap{max-width:none;padding:0}
  .card:hover{transform:none}
  .chart-card svg rect.tip-target{opacity:1!important}
  a{text-decoration:none;color:inherit}
}
"""
    # 打印时强制亮色令牌（复用亮色主题定义，避免第三份拷贝）
    css += "@media print{" + _light_rules.replace(':root[data-theme="light"]', ':root') + "}"
    css += """
/* ---- 折叠交互：整行可点、箭头旋转、内容淡入 ---- */
.section-fold>summary{padding:2px 10px 2px 2px;margin-left:-2px;border-radius:var(--r-3);transition:background var(--dur) ease}
.section-fold>summary:hover{background:color-mix(in srgb,var(--text) 7%,transparent)}
.section-fold>summary:hover h2,.section-fold>summary:hover .fold-toggle{color:var(--text)}
.section-fold .fold-toggle{display:inline-flex;align-items:center;gap:var(--sp-2);padding:2px 10px}
.section-fold .fold-toggle:after{content:"";width:6px;height:6px;border-right:2px solid currentColor;border-bottom:2px solid currentColor;transform:rotate(45deg);margin-top:-3px;transition:transform var(--dur) ease}
.section-fold[open] .fold-toggle:after{transform:rotate(-135deg);margin-top:2px}
.section-fold>.fold-body{animation:foldIn 200ms ease}
@keyframes foldIn{from{opacity:0;transform:translateY(-6px)}to{opacity:1;transform:none}}
.section-fold:not([open])>summary h2{color:var(--muted)}
.section-fold:not([open])>summary .fold-toggle{opacity:.8}
@media(prefers-reduced-motion:reduce){.section-fold>.fold-body{animation:none}}
/* ---- 背景装饰：极光 / 顶部光晕 / 颗粒噪点（纯 CSS，无脚本、无 canvas） ----
   与 .wrap 的 z-index 配对，装饰层恒在内容之下；亮色主题与打印直接关闭。 */
.bg-fx{position:fixed;inset:0;z-index:0;pointer-events:none;overflow:hidden;contain:layout paint}
.bg-fx .topglow{position:absolute;left:50%;top:-40vh;width:96vw;height:70vh;transform:translateX(-50%);
  filter:blur(80px);background:radial-gradient(ellipse at center,rgba(109,90,240,.34),transparent 68%)}
.bg-fx .aurora{position:absolute;inset:-20%;filter:blur(96px);opacity:.55}
.bg-fx .aurora span{position:absolute;display:block;border-radius:50%}
.bg-fx .a1{width:54vw;height:54vw;left:-10vw;top:-16vw;
  background:radial-gradient(circle,rgba(139,92,246,.85),transparent 62%);
  animation:bgdrift 26s ease-in-out infinite}
.bg-fx .a2{width:48vw;height:48vw;right:-8vw;top:4vw;
  background:radial-gradient(circle,rgba(34,211,238,.62),transparent 62%);
  animation:bgdrift 32s ease-in-out infinite reverse}
.bg-fx .a3{width:42vw;height:42vw;left:30vw;bottom:-16vw;
  background:radial-gradient(circle,rgba(59,130,246,.7),transparent 62%);
  animation:bgdrift 38s ease-in-out infinite}
@keyframes bgdrift{0%,100%{transform:translate3d(0,0,0) scale(1)}50%{transform:translate3d(4vw,3vw,0) scale(1.12)}}
body:after{content:"";position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.022;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3'/%3E%3C/filter%3E%3Crect width='160' height='160' filter='url(%23n)'/%3E%3C/svg%3E")}
.wrap{position:relative;z-index:1}
/* 亮色主题：参考 macOS 壁纸的柔和多色渐变——珊瑚 / 天蓝 / 薰衣草三层晕染，
   外加一层斜向高光，亮度保持在 0.93 以上，白色卡片与深色正文的对比不受影响。 */
:root[data-theme="light"] .bg-fx{
  background:
    radial-gradient(56% 54% at 2% -6%,rgba(255,166,132,.52),transparent 68%),
    radial-gradient(52% 50% at 98% -8%,rgba(118,178,255,.48),transparent 68%),
    radial-gradient(58% 56% at 82% 104%,rgba(158,140,255,.42),transparent 70%),
    radial-gradient(48% 46% at -2% 98%,rgba(120,222,206,.34),transparent 72%),
    linear-gradient(152deg,#fff4ec 0%,#ffedf2 20%,#f2f5ff 44%,#eef2ff 62%,#f6efff 82%,#fff7f0 100%)}
:root[data-theme="light"] .bg-fx:after{content:"";position:absolute;left:-25%;top:-45%;width:150%;height:95%;
  background:linear-gradient(102deg,transparent 32%,rgba(255,255,255,.7) 50%,transparent 68%);
  filter:blur(60px);transform:rotate(-7deg)}
:root[data-theme="light"] .bg-fx .topglow{
  background:radial-gradient(ellipse at center,rgba(255,198,150,.5),transparent 70%)}
:root[data-theme="light"] .bg-fx .aurora{opacity:.9;filter:blur(112px)}
:root[data-theme="light"] .bg-fx .a1{
  background:radial-gradient(circle,rgba(255,132,104,.62),transparent 60%)}
:root[data-theme="light"] .bg-fx .a2{
  background:radial-gradient(circle,rgba(104,168,255,.58),transparent 60%)}
:root[data-theme="light"] .bg-fx .a3{
  background:radial-gradient(circle,rgba(156,136,255,.58),transparent 60%)}
:root[data-theme="light"] body:after{opacity:.012}
@media(max-width:640px){
  /* 窄屏下四角晕染会被裁掉，改为纵向分层，保证冷暖三段都看得见 */
  :root[data-theme="light"] .bg-fx{
    background:
      radial-gradient(92% 34% at 8% -6%,rgba(255,166,132,.50),transparent 70%),
      radial-gradient(90% 34% at 96% 18%,rgba(118,178,255,.44),transparent 72%),
      radial-gradient(96% 36% at 78% 102%,rgba(158,140,255,.40),transparent 74%),
      linear-gradient(160deg,#fff4ec 0%,#f5f2ff 52%,#f7f0ff 100%)}
}
@media print{.bg-fx,body:after{display:none!important}}
@media(prefers-reduced-motion:reduce){.bg-fx .aurora span{animation:none!important}}
"""

    html_doc = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>签到栈 · 健康与额度</title>
<style>{css}</style>
<script>try{{var _q=location.search.match(/[?&]theme=(light|dark|auto)/);var _t=_q?_q[1]:localStorage.getItem('signin-stack-theme');if(_t!=='light'&&_t!=='dark'){{_t=(window.matchMedia&&window.matchMedia('(prefers-color-scheme: light)').matches)?'light':'dark';}}document.documentElement.setAttribute('data-theme',_t);}}catch(e){{}}</script>
</head>
<body>
<div class="bg-fx" aria-hidden="true">
  <div class="topglow"></div>
  <div class="aurora"><span class="a1"></span><span class="a2"></span><span class="a3"></span></div>
</div>
<div class="wrap">
  <div class="hero">
    <div class="brand">
      <div class="logo">S</div>
      <div>
        <h1>签到栈 · 健康与额度</h1>
        <div class="sub">WorkBuddy · Qoder CN · Qoder Intl · MiniMax Code · Trae CN</div>
      </div>
    </div>
    <div class="hero-side">
      <div class="hero-actions">
        <div class="theme-switch" role="group" aria-label="配色主题">
          <button type="button" data-theme-set="auto" aria-pressed="false">自动</button>
          <button type="button" data-theme-set="light" aria-pressed="false">亮</button>
          <button type="button" data-theme-set="dark" aria-pressed="false">暗</button>
        </div>
        <div class="pill {overall_class}"{jump_attr}><span class="dot"></span>{overall_text}</div>
      </div>
      <div class="sub hero-time">{mode} · {generated}</div>
      <div class="sub hero-note">{mode_note}</div>
    </div>
  </div>

  <div class="stats">
    <div class="stat"><div class="k">计划任务</div><div class="v">{tasks_total} <small>个</small></div></div>
    <div class="stat"><div class="k">Ready</div><div class="v">{ready} <small>/ {tasks_total}</small></div></div>
    <div class="stat"><div class="k">在线额度</div><div class="v">{online_ok} <small>/ {online_total}</small></div></div>
    <div class="stat"><div class="k">健康提醒</div><div class="v">{warn_count} <small>WARN · {fail_count} FAIL</small></div></div>
  </div>

  <nav class="section-nav" aria-label="页面导航">
    <a href="#platforms">平台</a>
    <a href="#runway">跑道</a>
    <a href="#trend">趋势</a>
    <a href="#expiry">到期</a>
    <a href="#credit">量化</a>
    <a href="#tasks">任务</a>
    <a href="#logs">日志</a>
    <a href="#issues">关注</a>
  </nav>

  <div class="grid" id="platforms">{cards}</div>

  <div class="section" id="runway"><h2>跑道与到期治理</h2>{runway_html}</div>

  <div class="section" id="trend"><h2>积分趋势</h2>{trend_html}</div>

  <details class="section section-fold" id="expiry" open>
    <summary><h2>到期明细</h2><span class="fold-toggle" aria-hidden="true"></span></summary>
    <div class="fold-body">{expiry_html}</div>
  </details>

  <details class="section section-fold" id="credit" open>
    <summary><h2>积分量化</h2><span class="fold-toggle" aria-hidden="true"></span></summary>
    <div class="fold-body">{credit_html}</div>
  </details>

  <details class="section section-fold" id="tasks" open>
    <summary><h2>任务状态</h2><span class="fold-toggle" aria-hidden="true"></span></summary>
    <div class="fold-body"><div class="panel">{task_html}</div></div>
  </details>

  <details class="section section-fold" id="logs" open>
    <summary><h2>日志与最近结果</h2><span class="fold-toggle" aria-hidden="true"></span></summary>
    <div class="fold-body"><div class="panel">{log_html}</div></div>
  </details>

  <div class="section" id="lifecycle"><h2>生命周期</h2><div class="life">{lifecycle_html}</div></div>

  <div class="section" id="issues"><h2>需要关注</h2><div class="panel"><ul class="issues">{issue_html}{unavailable_html}</ul></div></div>

  <div class="footer">
    <div>只读报告 · 根目录 {root}</div>
  </div>

  <details class="diag notes">
    <summary>口径与说明（跑道 / 趋势 / 消耗）</summary>
    <div class="diag-body notes-body">{notes_html}</div>
  </details>

  <details class="diag">
    <summary>离线诊断日志</summary>
    <div class="diag-body">
      <div class="diag-bar">
        <span>只有排错时再展开；可复制给 AI 分析。日志仅本机，不含登录凭证。</span>
        <button type="button" class="diag-copy" onclick="copyDiag(this)">复制日志</button>
      </div>
      <pre id="diag-text">{diag_text}</pre>
    </div>
  </details>
</div>
{diag_js}
</body>
</html>""".format(
        css=css,
        overall_class=overall_class,
        jump_attr=jump_attr,
        overall_text=esc(overall_text),
        mode=mode,
        generated=esc(generated),
        tasks_total=len(tasks),
        ready=ready,
        online_ok=online_ok,
        online_total=online_total,
        warn_count=warn_count,
        fail_count=fail_count,
        cards=cards,
        runway_html=runway_html,
        expiry_html=expiry_html,
        trend_html=trend_html,
        credit_html=credit_html,
        notes_html=notes_html,
        diag_text=diag_text,
        diag_js=diag_js,
        task_html=task_html,
        log_html=log_html,
        lifecycle_html=lifecycle_html,
        issue_html=issue_html,
        unavailable_html=unavailable_html,
        mode_note=esc(mode_note),
        root=esc(health.get("root", "")),
    )
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_doc, encoding="utf-8")
    print("html_report=" + str(out))
    try:
        import weekly
        weekly_path = weekly.write(health, out.parent)
        print("weekly_report=" + str(weekly_path))
    except Exception as exc:
        print("weekly_report_error=%s: %s" % (type(exc).__name__, exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

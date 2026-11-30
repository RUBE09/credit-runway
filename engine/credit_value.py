#!/usr/bin/env python3
"""Read-only credit cognition for the sign-in stack.

The report shows stock value from plan unit prices per platform. Task-capacity
and token-equivalent fields remain in --json output for diagnostics; they are
not rendered in the HTML or default text output.
"""

import argparse
import html
import json
import math
import sys
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_RATES = HERE / "credit_rates.json"
DEFAULT_ONLINE = HERE / "reports" / ".online.json"
TASK_KEYS = ("light", "medium", "heavy")
# MANIFEST 要求 credit_rates.json 每月手动更新；超过这个天数就在页面/CLI 提醒。
RATE_STALE_DAYS = 35


def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def rate_age_days(updated, now=None):
    """Days since meta.updated (YYYY-MM-DD); None when the date is missing or unparseable."""
    try:
        stamp = datetime.strptime(str(updated).strip()[:10], "%Y-%m-%d")
    except (TypeError, ValueError, AttributeError):
        return None
    return ((now or datetime.now()) - stamp).days


def num(value, default=0.0):
    """Parse a number; NaN/inf strings are rejected like junk."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def fmt_num(value, digits=2):
    if value is None:
        return "—"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "—"
    text = ("{:,.%df}" % digits).format(value)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def money_round(value):
    try:
        return float(Decimal(str(value)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP))
    except (ArithmeticError, ValueError, TypeError):
        return num(value)


def fmt_money(value):
    if value is None:
        return "—"
    return "¥{:,.2f}".format(money_round(value))


def fmt_money_range(low, high):
    if low is None or high is None:
        return "—"
    low = float(low)
    high = float(high)
    if abs(low) < 0.005 and abs(high) < 0.005:
        return "¥0"
    if abs(high - low) < 0.005:
        return fmt_money(low)
    return "%s–%s" % (fmt_money(low), fmt_money(high).lstrip("¥"))


def fmt_unit(value):
    if value is None:
        return "—"
    text = ("%.5f" % float(value)).rstrip("0").rstrip(".")
    return "¥" + text


def load_rates(path=None):
    path = Path(path or DEFAULT_RATES)
    return json.loads(path.read_text(encoding="utf-8"))


def token_blended_price(anchor):
    input_share = num((anchor or {}).get("input_share"), 0.8)
    input_price = num((anchor or {}).get("peak_input_cny_per_m"))
    output_price = num((anchor or {}).get("peak_output_cny_per_m"))
    return input_price * input_share + output_price * (1.0 - input_share)


def tokens_for_value(value_cny, anchor):
    price = token_blended_price(anchor)
    if price <= 0 or value_cny is None:
        return None
    return float(value_cny) / price * 1000000.0


def compute(online_rows, rates, order=None):
    online_map = {row.get("platform"): row for row in online_rows or []}
    names = list(order or (rates.get("platforms") or {}).keys())
    meta = rates.get("meta") or {}
    band = num(meta.get("value_band_pct"), 0) / 100.0
    anchor = meta.get("token_anchor") or {}
    rows = []
    totals = {
        "balance": 0.0,
        "value_low": 0.0,
        "value_high": 0.0,
        "value_point": 0.0,
        "tasks": {key: 0 for key in TASK_KEYS},
        "tokens": 0.0,
        "tokens_low": 0.0,
        "tokens_high": 0.0,
    }

    for name in names:
        rate = (rates.get("platforms") or {}).get(name)
        if not rate:
            continue
        data = online_map.get(name) or {}
        available = data.get("status") == "ok" and data.get("remaining") is not None
        row = {
            "name": name,
            "available": available,
            "balance": None,
            "value_point": None,
            "value_low": None,
            "value_high": None,
            "tasks": {key: 0 for key in TASK_KEYS},
            "tokens": None,
            "tokens_low": None,
            "tokens_high": None,
            "unit_low": num(rate.get("unit_low_cny")),
            "unit_high": num(rate.get("unit_high_cny")),
            "unit_note": rate.get("unit_note", ""),
            "task_basis": rate.get("task_basis", ""),
            "sources": rate.get("sources") or [],
        }
        if available:
            balance = num(data.get("remaining"))
            row["balance"] = balance
            point = balance * row["unit_low"]
            row["value_point"] = money_round(point)
            row["value_low"] = money_round(point * (1.0 - band))
            row["value_high"] = money_round(point * (1.0 + band))
            for key in TASK_KEYS:
                task = (rate.get("tasks") or {}).get(key) or {}
                credits = num(task.get("credits"))
                row["tasks"][key] = int(balance // credits) if credits > 0 else 0
            row["tokens"] = tokens_for_value(point, anchor)
            row["tokens_low"] = tokens_for_value(point * (1.0 - band), anchor)
            row["tokens_high"] = tokens_for_value(point * (1.0 + band), anchor)

            totals["balance"] += balance
            totals["value_point"] += point
            totals["value_low"] += row["value_low"]
            totals["value_high"] += row["value_high"]
            for key in TASK_KEYS:
                totals["tasks"][key] += row["tasks"][key]
            if row["tokens"] is not None:
                totals["tokens"] += row["tokens"]
                totals["tokens_low"] += row["tokens_low"]
                totals["tokens_high"] += row["tokens_high"]
        rows.append(row)

    return {
        "updated": meta.get("updated", ""),
        "meta": meta,
        "band_pct": num(meta.get("value_band_pct")),
        "anchor": anchor,
        "rows": rows,
        "totals": totals,
        "available_count": sum(1 for row in rows if row["available"]),
    }


def _source_links(sources):
    links = []
    for source in sources or []:
        label = esc(source.get("label") or source.get("url"))
        url = esc(source.get("url") or "#")
        links.append('<a href="%s" target="_blank" rel="noopener">%s</a>' % (url, label))
    return " · ".join(links)


def build_section(online_rows, rates_path=None, order=None, colors=None):
    try:
        rates = load_rates(rates_path)
    except (OSError, ValueError):
        return '<div class="panel"><div class="note">积分量化费率文件不可用。</div></div>'

    result = compute(online_rows, rates, order)
    if not result["rows"]:
        return '<div class="panel"><div class="note">没有可用的积分量化配置。</div></div>'
    if result["available_count"] == 0:
        return ('<div class="panel"><div class="note">本次未查询在线额度，'
                '积分量化暂不可用；运行详细查询后显示。</div></div>')

    totals = result["totals"]
    palette = ("#60a5fa", "#a78bfa", "#22d3ee", "#fbbf24", "#34d399")
    color_map = colors if isinstance(colors, dict) else {}

    def row_color(name, index):
        return color_map.get(name) or palette[index % len(palette)]

    total_point = sum(float(row.get("value_point") or 0)
                      for row in result["rows"] if row.get("available"))
    segments = []
    legend_items = []
    for index, row in enumerate(result["rows"]):
        if not row.get("available") or not row.get("value_point"):
            continue
        share = (float(row["value_point"]) / total_point * 100.0) if total_point > 0 else 0.0
        color = row_color(row["name"], index)
        segments.append(
            '<span class="quant-seg" style="width:%.2f%%;background:%s" '
            'title="%s · %.1f%% · %s"></span>' % (
                share, esc(color), esc(row["name"]), share,
                esc(fmt_money_range(row["value_low"], row["value_high"])),
            )
        )
        legend_items.append(
            '<span class="quant-legend-item"><i style="background:%s"></i>'
            '%s %.0f%%</span>' % (color, esc(row["name"]), share)
        )
    segments_html = "".join(segments) or '<span class="quant-empty">暂无可比构成</span>'
    legend_html = ('<div class="quant-legend">%s</div>' % "".join(legend_items)
                   if legend_items else "")

    head = """
<div class="quant-head">
  <div class="quant-total">
    <div class="k">存量价值</div>
    <div class="v">{value}</div>
    <div class="s">按套餐单价 ±{band}% · 在线 {count} 个平台</div>
  </div>
  <div class="quant-mix">
    <div class="quant-mix-top"><span>价值构成</span><span>按中值估算</span></div>
    <div class="quant-bar">{segments}</div>
    {legend}
  </div>
</div>
""".format(
        value=fmt_money_range(totals["value_low"], totals["value_high"]),
        band=fmt_num(result["band_pct"], 0),
        count=result["available_count"],
        segments=segments_html,
        legend=legend_html,
    )

    body_rows = []
    for index, row in enumerate(result["rows"]):
        color = row_color(row["name"], index)
        if row["available"]:
            body_rows.append(
                '<tr><td><b><span class="quant-dot" style="background:%s"></span>%s</b></td>'
                '<td class="num">%s</td>'
                '<td class="num unit" title="%s">%s</td>'
                '<td class="num">%s</td></tr>' % (
                    esc(color), esc(row["name"]), fmt_num(row["balance"]),
                    esc(row["unit_note"]), fmt_unit(row["unit_low"]),
                    fmt_money_range(row["value_low"], row["value_high"]),
                )
            )
        else:
            body_rows.append(
                '<tr class="muted"><td><b><span class="quant-dot" style="background:%s;opacity:.35"></span>%s</b></td>'
                '<td class="num">—</td>'
                '<td class="num unit" title="%s">%s</td>'
                '<td class="num">—</td></tr>' % (
                    esc(color), esc(row["name"]), esc(row["unit_note"]), fmt_unit(row["unit_low"]),
                )
            )

    body_rows.append(
        '<tr class="total-row"><td><b>合计</b></td><td class="num">%s</td>'
        '<td class="num">—</td><td class="num">%s</td></tr>' % (
            fmt_num(totals["balance"]),
            fmt_money_range(totals["value_low"], totals["value_high"]),
        )
    )

    table = (
        '<div class="table-wrap"><table class="quant-table">'
        '<thead><tr><th>平台</th><th>余额</th><th>套餐单价</th><th>存量价值</th></tr></thead>'
        '<tbody>%s</tbody></table></div>' % "".join(body_rows)
    )

    note = ('<div class="quant-note">存量价值按当前套餐内单价折算，±%s%% 为价格/汇率波动带；'
            '构成按中值估算，仅用于认知；加购价不进入主区间。此区块不做到期分析。%s</div>') % (
        fmt_num(result["band_pct"], 0),
        "部分平台未查询，合计仅包含在线成功的平台。" if result["available_count"] < len(result["rows"]) else "",
    )
    stale = stale_warning(result["updated"])
    if stale:
        note += ('<div class="quant-note is-stale" title="MANIFEST 要求每月更新 credit_rates.json">'
                 '%s</div>' % esc(stale))

    source_items = []
    for row in result["rows"]:
        source_items.append(
            '<li><b>%s</b>：%s；%s</li>' % (
                esc(row["name"]), esc(row["unit_note"]),
                _source_links(row["sources"]),
            )
        )
    sources = (
        '<details class="quant-src"><summary>口径、单价与来源</summary>'
        '<div class="quant-src-body">'
        '<ul>%s</ul>'
        '<p>费率更新：%s。每月只需修改 <code>credit_rates.json</code> 的价格与日期；'
        '本区块只做认知折算，不含到期、使用顺序、个人校准或治理分析。</p>'
        '</div></details>' % (
            "".join(source_items), esc(result["updated"]),
        )
    )

    return head + table + note + sources


def stale_warning(updated, now=None):
    """Reminder text when the rate table is older than RATE_STALE_DAYS; '' when fresh."""
    age = rate_age_days(updated, now=now)
    if age is None:
        return "⚠ 费率表缺少有效的 updated 日期，请更新 credit_rates.json。"
    if age <= RATE_STALE_DAYS:
        return ""
    return ("⚠ 费率已 %d 天未更新（credit_rates.json 的 updated 为 %s），"
            "量化结果仅供参考；按 MANIFEST 每月核对一次价格与汇率。"
            % (age, str(updated)[:10]))


def render_text(result):
    totals = result["totals"]
    lines = [
        "积分量化（口径 %s）" % (result["updated"] or "未标注"),
        "存量价值：%s（套餐单价 ±%s%%）" % (
            fmt_money_range(totals["value_low"], totals["value_high"]),
            fmt_num(result["band_pct"], 0)),
        "",
        "| 平台 | 余额 | 套餐单价 | 存量价值 |",
        "|---|---:|---:|---:|",
    ]
    stale = stale_warning(result["updated"])
    if stale:
        lines.insert(1, stale)
    for row in result["rows"]:
        if row["available"]:
            lines.append("| %s | %s | %s | %s |" % (
                row["name"], fmt_num(row["balance"]), fmt_unit(row["unit_low"]),
                fmt_money_range(row["value_low"], row["value_high"]),
            ))
        else:
            lines.append("| %s | — | %s | — |" % (
                row["name"], fmt_unit(row["unit_low"])))
    lines.append("| **合计** | **%s** | — | **%s** |" % (
        fmt_num(totals["balance"]),
        fmt_money_range(totals["value_low"], totals["value_high"]),
    ))
    return "\n".join(lines)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--online", default=str(DEFAULT_ONLINE))
    parser.add_argument("--rates", default=str(DEFAULT_RATES))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    try:
        online = json.loads(Path(args.online).read_text(encoding="utf-8"))
        rates = load_rates(args.rates)
    except (OSError, ValueError) as exc:
        print("无法读取输入：%s" % exc)
        return 1

    result = compute(online.get("platforms") or [], rates)
    if result["available_count"] == 0:
        print("没有在线额度数据，无法量化。")
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

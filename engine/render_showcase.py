# -*- coding: utf-8 -*-
"""旗舰演示版渲染器：不限体积，追求视觉表现。

与正式 render_html.py 完全独立：
- 只读取 examples/ 下的 4 份数据 + engine 的分析模块；
- 输出单文件 HTML（仍自包含，无外部依赖）；
- 进入正式流程前不影响任何判卷测试。

视觉要素：深空粒子、极光、地平线网格、玻璃拟态、3D 额度地形、
极坐标跑道环、四维雷达、滚动进场、数字滚动、滚动监听导航。
"""
import io
import json
import math
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import runway as runway_mod          # noqa: E402
import usage_history                  # noqa: E402
import credit_value                   # noqa: E402

EXAMPLES = os.path.join(ROOT, "examples")


def load_json(name):
    with io.open(os.path.join(EXAMPLES, name), encoding="utf-8-sig") as fh:
        return json.load(fh)


def load_history():
    rows = []
    path = os.path.join(EXAMPLES, "usage-history.jsonl")
    if not os.path.exists(path):
        return rows
    with io.open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def fmt(value, digits=2):
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if abs(number - round(number)) < 0.005:
        return "{:,}".format(int(round(number)))
    return "{:,.{d}f}".format(number, d=digits)


def num(value):
    """把外部数据里的数字稳妥地转成 float；非法值返回 None 而不是抛错。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 数据准备
online = load_json("online.json")
health = load_json("health.json")
rows = [r for r in (online.get("platforms") or [])]
names = [r.get("platform") for r in rows]

history = load_history()
generated = online.get("generated_at") or health.get("generated_at")

try:
    daily = usage_history.daily_series(rows, history=history, generated_at=generated)
except Exception:
    daily = {"days": [], "totals": [], "balance": [], "by_platform": {},
             "balance_by_platform": {}}

try:
    runway_data = runway_mod.analyze(rows)
except Exception:
    runway_data = {"platforms": [], "total_balance": 0}

try:
    rates = credit_value.load_rates()
    quant = credit_value.compute(rows, rates)
except Exception:
    quant = None

total_balance = sum(num(r.get("remaining")) or 0 for r in rows
                    if r.get("status") == "ok")
ok_count = sum(1 for r in rows if r.get("status") == "ok")
shortest_days = None
_rw_values = []
for _p in (runway_data.get("platforms") or []):
    _v = _p.get("effective_runway")
    if _v is None:
        _v = _p.get("expiry_runway")
    _v = num(_v)
    if _v is not None:
        _rw_values.append((_v, _p.get("platform") or ""))
if _rw_values:
    shortest_days = int(round(min(_rw_values)[0]))

# 平台配色（与正式版保持一致的语义）
ACCENTS = {
    "WorkBuddy": "#34d399",
    "Qoder CN": "#a78bfa",
    "Qoder Intl": "#60a5fa",
    "MiniMax Code": "#fb923c",
    "Trae CN": "#fb7185",
}

# ---------------------------------------------------------------- 辅助
def soonest_days(row):
    soon = None
    for pack in (row.get("packs") or []):
        days = num(pack.get("days_left"))
        if days is None:
            continue
        if soon is None or days < soon:
            soon = days
    return soon


def spark_svg(values, accent, uid):
    """14 天消耗迷你走势（开方压缩，避免尖峰压平）。"""
    vals = [num(v) or 0.0 for v in (values or [])][-14:]
    if len(vals) < 2:
        vals = [0.0, 0.0]
    peak = max(vals) or 1.0
    width, height, pad = 200, 44, 4
    coords = []
    for index, value in enumerate(vals):
        x = pad + (width - 2 * pad) * index / float(len(vals) - 1)
        y = height - pad - (value / peak) ** 0.55 * (height - 2 * pad)
        coords.append((x, y))
    line = " ".join("%.1f,%.1f" % (x, y) for x, y in coords)
    area = "%.1f,%d %s %.1f,%d" % (coords[0][0], height, line, coords[-1][0], height)
    return ('<svg class="spark" viewBox="0 0 %d %d" preserveAspectRatio="none" '
            'aria-hidden="true" focusable="false">'
            '<defs><linearGradient id="sp%d" x1="0" y1="0" x2="0" y2="1">'
            '<stop offset="0%%" stop-color="%s" stop-opacity=".38"/>'
            '<stop offset="100%%" stop-color="%s" stop-opacity="0"/>'
            '</linearGradient></defs>'
            '<polygon points="%s" fill="url(#sp%d)"/>'
            '<polyline points="%s" fill="none" stroke="%s" stroke-width="1.6" '
            'vector-effect="non-scaling-stroke" stroke-linejoin="round" '
            'stroke-linecap="round"/></svg>'
            % (width, height, uid, accent, accent, area, uid, line, accent))


# ---------------------------------------------------------------- 平台卡
platform_cards = []
for index, row in enumerate(rows):
    name = row.get("platform") or "?"
    accent = ACCENTS.get(name, "#60a5fa")
    remaining = num(row.get("remaining"))
    status = row.get("status")
    ok = status == "ok"
    packs = row.get("packs") or []
    soon = soonest_days(row)
    soon_amount = 0.0
    if soon is not None:
        for pack in packs:
            days = num(pack.get("days_left"))
            if days is not None and abs(days - soon) < 0.01:
                soon_amount = num(pack.get("remaining")) or 0
                break
    expire_text = "暂无到期压力" if soon is None else "还有 %d 天到期 %s" % (
        max(0, int(round(soon))), fmt(soon_amount))
    percent = 0.0
    if ok and remaining:
        total = sum(num(p.get("total")) or 0 for p in packs) or remaining
        if total:
            percent = max(0.0, min(100.0, remaining / total * 100))
    spark = spark_svg((daily.get("by_platform") or {}).get(name), accent, index)
    platform_cards.append("""
      <article class="pcard reveal" style="--accent:{accent};--delay:{delay}ms" data-tilt>
        <div class="pcard-glow"></div>
        <header class="pcard-head">
          <span class="pcard-dot"></span>
          <h3>{name}</h3>
          <span class="chip {state}">{state_text}</span>
        </header>
        <div class="pcard-value" data-count="{value}" data-digits="{digits}">{initial}</div>
        <div class="pcard-caption">剩余额度</div>
        <div class="pcard-spark">{spark}</div>
        <div class="pcard-track"><span data-w="{percent:.1f}%"></span></div>
        <div class="pcard-foot">
          <span class="pcard-expire">{expire}</span>
          <span class="pcard-packs">{packs} 个活跃包</span>
        </div>
      </article>""".format(
        accent=accent,
        delay=index * 90,
        name=name,
        state="ok" if ok else "warn",
        state_text="在线" if ok else "未查询",
        value=("" if remaining is None else "%.2f" % remaining),
        initial=fmt(remaining),
        digits=2,
        percent=percent,
        expire=expire_text,
        packs=len(packs),
        spark=spark,
    ))
platform_cards = "".join(platform_cards)

# ---------------------------------------------------------------- 跑道环
runway_rows = runway_data.get("platforms") or []
runway_cards = []
for row in runway_rows:
    name = row.get("platform") or "?"
    accent = ACCENTS.get(name, "#60a5fa")
    effective = num(row.get("effective_runway"))
    if effective is None:
        effective = num(row.get("expiry_runway"))
    if effective is None:
        continue
    ratio = max(0.0, min(1.0, effective / 35.0))
    deg = ratio * 360.0
    tone = "#fb7185" if effective < 7 else ("#fbbf24" if effective < 15 else "#34d399")
    runway_cards.append("""
      <div class="ring reveal" style="--accent:{accent};--deg:{deg:.1f}deg;--tone:{tone}">
        <div class="ring-ticks"></div>
        <div class="ring-hole">
          <b>{days}</b><small>天</small>
        </div>
        <span class="ring-name">{name}</span>
      </div>""".format(accent=accent, deg=deg, tone=tone,
                       days=int(round(effective)), name=name))
runway_cards = "".join(runway_cards)

# ---------------------------------------------------------------- 余额轨迹
points = [(i, v) for i, v in enumerate(daily.get("balance") or []) if v is not None]
trend_svg = ""
trend_dot = ""
if len(points) > 1:
    width, height, pad = 1320, 300, 30
    values = [v for _, v in points]
    low, high = min(values), max(values)
    span = (high - low) or 1.0
    span_x = max(1, len(daily.get("balance") or []) - 1)
    coords = []
    for index, value in points:
        x = pad + (width - 2 * pad) * index / float(span_x)
        y = height - pad - (value - low) / span * (height - 2 * pad)
        coords.append((x, y))
    line = " ".join("%.1f,%.1f" % (x, y) for x, y in coords)
    area = "%.1f,%d %s %.1f,%d" % (coords[0][0], height - pad + 6, line,
                                   coords[-1][0], height - pad + 6)
    trend_svg = """
      <svg class="trend" viewBox="0 0 {w} {h}" preserveAspectRatio="none"
           role="img" aria-label="最近三十天总余额走势">
        <defs>
          <linearGradient id="lineGrad" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stop-color="#34d399"/>
            <stop offset="55%" stop-color="#60a5fa"/>
            <stop offset="100%" stop-color="#a78bfa"/>
          </linearGradient>
          <linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#60a5fa" stop-opacity=".38"/>
            <stop offset="100%" stop-color="#60a5fa" stop-opacity="0"/>
          </linearGradient>
        </defs>
        <polygon class="trend-area" points="{area}" fill="url(#areaGrad)"/>
        <polyline class="trend-line" points="{line}" fill="none"
                  stroke="url(#lineGrad)" stroke-width="2.4"
                  vector-effect="non-scaling-stroke"
                  stroke-linejoin="round" stroke-linecap="round"/>
      </svg>""".format(w=width, h=height, area=area, line=line)
    last_x, last_y = coords[-1]
    trend_dot = ('<div class="tdot" style="left:%.2f%%;top:%.2f%%"><b>%s</b></div>'
                 % (last_x / width * 100.0, last_y / height * 100.0,
                    fmt(values[-1], 0)))
    day_labels = ('<span>%s</span><span>%s</span>'
                  % ((daily.get("days") or [""])[0],
                     (daily.get("days") or [""])[-1]))
else:
    trend_svg = '<div class="empty">暂无趋势样本</div>'
    day_labels = "<span></span><span></span>"

# ---------------------------------------------------------------- 到期环
expiry_items = []
for row in rows:
    soon = soonest_days(row)
    if soon is None:
        continue
    expiry_items.append((row.get("platform"), soon, row.get("remaining") or 0,
                         ACCENTS.get(row.get("platform"), "#60a5fa")))
segments = []
cursor = 0.0
for name, days, amount, accent in expiry_items:
    weight = max(6.0, min(40.0, 40.0 - days))
    segments.append((accent, cursor, cursor + weight))
    cursor += weight
total_weight = cursor or 1.0
grad_parts = ["%s %.2f%% %.2f%%" % (c, s / total_weight * 100, e / total_weight * 100)
              for c, s, e in segments]
donut = ("conic-gradient(from -90deg, %s)" % ", ".join(grad_parts)
         if grad_parts else "conic-gradient(#233, #233)")

quant_total = ""
if isinstance(quant, dict):
    _totals = quant.get("totals") or {}
    _low = num(_totals.get("value_low"))
    _high = num(_totals.get("value_high"))
    if _low and _high:
        quant_total = "¥%s – %s" % (fmt(_low, 0), fmt(_high, 0))

# ---------------------------------------------------------------- 能力矩阵（雷达）
RUNWAY_BY_NAME = {name: value for value, name in _rw_values}
RAW_AXES = {"balance": [], "runway": [], "packs": [], "expiry": []}
for row in rows:
    name = row.get("platform") or "?"
    soon = soonest_days(row)
    RAW_AXES["balance"].append(num(row.get("remaining")) or 0.0)
    RAW_AXES["runway"].append(num(RUNWAY_BY_NAME.get(name)) or 0.0)
    RAW_AXES["packs"].append(float(len(row.get("packs") or [])))
    RAW_AXES["expiry"].append(soon if soon is not None else 60.0)


def normalize(values, floor=0.18):
    """平台间秩归一化：按排名铺开到 [floor, 1]，避免单个离群值把其余压成细刺。"""
    count = len(values)
    if count < 2:
        return [0.7 for _ in values]
    order = sorted(range(count), key=lambda i: values[i])
    scores = [0.0] * count
    for rank, index in enumerate(order):
        scores[index] = floor + (1.0 - floor) * rank / float(count - 1)
    return scores


NORM = {key: normalize(vals) for key, vals in RAW_AXES.items()}
AXIS_DEFS = [
    ("余额", "balance", lambda v: fmt(v, 0), "积分"),
    ("跑道", "runway", lambda v: "%d 天" % int(round(v)), "天"),
    ("活跃包", "packs", lambda v: "%d 个" % int(round(v)), "个"),
    ("到期充裕", "expiry", lambda v: "%d 天" % int(round(v)), "天"),
]

radar_series = []
for index, row in enumerate(rows):
    name = row.get("platform") or "?"
    radar_series.append({
        "name": name,
        "accent": ACCENTS.get(name, "#60a5fa"),
        "values": [NORM[key][index] for _, key, _, _ in AXIS_DEFS],
    })

CX = CY = 210.0
RADIUS = 128.0


def radar_points(values, cx=CX, cy=CY, radius=RADIUS):
    out = []
    for index, value in enumerate(values):
        angle = -math.pi / 2 + index * (math.pi * 2 / 4)
        out.append("%.1f,%.1f" % (cx + math.cos(angle) * radius * value,
                                  cy + math.sin(angle) * radius * value))
    return " ".join(out)


radar_grid = []
for level in (0.25, 0.5, 0.75, 1.0):
    radar_grid.append('<polygon points="%s" fill="none" stroke="rgba(255,255,255,%.2f)"/>'
                      % (radar_points([level] * 4), 0.05 + level * 0.06))
radar_axes = []
radar_labels = []
for index, (label, _, _, _) in enumerate(AXIS_DEFS):
    angle = -math.pi / 2 + index * (math.pi * 2 / 4)
    radar_axes.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" '
                      'stroke="rgba(255,255,255,.07)"/>'
                      % (CX, CY, CX + math.cos(angle) * RADIUS,
                         CY + math.sin(angle) * RADIUS))
    lx = CX + math.cos(angle) * 156
    ly = CY + math.sin(angle) * 156
    anchor = "middle" if abs(math.cos(angle)) < 0.4 else ("start" if math.cos(angle) > 0 else "end")
    radar_labels.append('<text x="%.1f" y="%.1f" text-anchor="%s" fill="#a9b6d4" '
                        'font-size="13" letter-spacing=".06em">%s</text>'
                        % (lx, ly + 4, anchor, label))

radar_polys = []
for item in radar_series:
    radar_polys.append(
        '<polygon class="radar-shape" points="%s" fill="%s" fill-opacity=".1" '
        'stroke="%s" stroke-width="2" stroke-linejoin="round"/>'
        % (radar_points(item["values"]), item["accent"], item["accent"]))
radar_legend = "".join(
    '<span><i style="background:%s"></i>%s</span>' % (item["accent"], item["name"])
    for item in radar_series)
radar_svg = ('<svg class="radar" viewBox="0 0 460 420" role="img" '
             'aria-label="五个平台在余额、跑道、活跃包、到期充裕四个维度的对比雷达图">'
             '%s%s%s%s</svg>'
             % ("".join(radar_grid), "".join(radar_axes),
                "".join(radar_polys), "".join(radar_labels)))

# 各维度领先者
axis_leaders = []
for label, key, formatter, _unit in AXIS_DEFS:
    vals = RAW_AXES[key]
    if not vals:
        continue
    best_index = vals.index(max(vals))
    axis_leaders.append(
        '<li><span class="axis-k">%s</span>'
        '<i style="background:%s;box-shadow:0 0 12px %s"></i>'
        '<b>%s</b><em>%s</em></li>'
        % (label, radar_series[best_index]["accent"], radar_series[best_index]["accent"],
           formatter(max(vals)), radar_series[best_index]["name"]))
axis_leaders = "".join(axis_leaders)

# ---------------------------------------------------------------- 额度地形（等距柱体）
_city_vals = [num(r.get("remaining")) or 0.0 for r in rows]
_city_peak = (max(_city_vals) if _city_vals else 0.0) or 1.0
CITY_W, CITY_H = 1200, 430
CITY_BASE = 372.0
CITY_STEP = 208.0
CITY_X0 = 112.0
CITY_BAR = 88.0
CITY_DEPTH = 62.0
CITY_DY = CITY_DEPTH * 0.5

city_grid = []
for step in range(0, 6):
    y = CITY_BASE + 6 - step * 13
    x1 = 44 + step * 22
    x2 = 1080 + step * 22
    city_grid.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" '
                     'stroke="#60a5fa" stroke-opacity=".2"/>' % (x1, y, x2, y))
for step in range(0, 11):
    x = 44 + step * 108
    city_grid.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" '
                     'stroke="#60a5fa" stroke-opacity=".12"/>'
                     % (x, CITY_BASE + 6, x + 5 * 22, CITY_BASE + 6 - 5 * 13))

city_bars = []
city_legend = []
for index, row in enumerate(rows):
    name = row.get("platform") or "?"
    accent = ACCENTS.get(name, "#60a5fa")
    value = num(row.get("remaining")) or 0.0
    height = 42 + 232 * (value / _city_peak) ** 0.62
    x = CITY_X0 + index * CITY_STEP
    top = CITY_BASE - height
    city_bars.append("""
      <g class="cbar" style="--i:{i};--accent:{accent}">
        <ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="{rx:.1f}" ry="17"
                 fill="{accent}" opacity=".22"/>
        <polygon points="{sx1:.1f},{sy1:.1f} {sx2:.1f},{sy2:.1f} {sx3:.1f},{sy3:.1f} {sx4:.1f},{sy4:.1f}"
                 fill="{accent}" opacity=".38"/>
        <polygon points="{tx1:.1f},{ty1:.1f} {tx2:.1f},{ty2:.1f} {tx3:.1f},{ty3:.1f} {tx4:.1f},{ty4:.1f}"
                 fill="{accent}" opacity=".92"/>
        <rect class="cfront" x="{x:.1f}" y="{top:.1f}" width="{w}" height="{h:.1f}"
              fill="url(#cg{i})"/>
        <text class="cval" x="{label_x:.1f}" y="{label_y:.1f}" text-anchor="middle"
              fill="#e9f0ff" font-size="21" font-weight="700">{label}</text>
        <title>{name} · {label}</title>
      </g>""".format(
        i=index, accent=accent, x=x, top=top, w=CITY_BAR, h=height,
        label_x=x + (CITY_BAR + CITY_DEPTH) / 2,
        label_y=top - CITY_DY - 14,
        cx=x + CITY_BAR / 2 + CITY_DEPTH / 2, cy=CITY_BASE + 8, rx=CITY_BAR * 0.92,
        sx1=x + CITY_BAR, sy1=top,
        sx2=x + CITY_BAR + CITY_DEPTH, sy2=top - CITY_DY,
        sx3=x + CITY_BAR + CITY_DEPTH, sy3=CITY_BASE - CITY_DY,
        sx4=x + CITY_BAR, sy4=CITY_BASE,
        tx1=x, ty1=top,
        tx2=x + CITY_DEPTH, ty2=top - CITY_DY,
        tx3=x + CITY_BAR + CITY_DEPTH, ty3=top - CITY_DY,
        tx4=x + CITY_BAR, ty4=top,
        name=name, label=fmt(value, 0),
    ))
    city_legend.append(
        '<li><i style="background:%s;box-shadow:0 0 12px %s"></i>'
        '<span>%s</span><b>%s</b></li>'
        % (accent, accent, name, fmt(value, 0)))

city_grads = "".join(
    '<linearGradient id="cg%d" x1="0" y1="0" x2="0" y2="1">'
    '<stop offset="0%%" stop-color="%s" stop-opacity=".95"/>'
    '<stop offset="100%%" stop-color="%s" stop-opacity=".28"/>'
    '</linearGradient>'
    % (index, ACCENTS.get(row.get("platform"), "#60a5fa"),
       ACCENTS.get(row.get("platform"), "#60a5fa"))
    for index, row in enumerate(rows))

city_svg = ('<svg class="city-svg" viewBox="0 0 %d %d" '
            'preserveAspectRatio="xMidYMid meet" role="img" '
            'aria-label="五个平台剩余额度的等距柱状对比">'
            '<defs>%s</defs>%s%s</svg>'
            % (CITY_W, CITY_H, city_grads, "".join(city_grid), "".join(city_bars)))
city_legend = "".join(city_legend)

updated = generated or datetime.now().isoformat(timespec="seconds")
date_text = updated.replace("T", " ")[:16]

# ---------------------------------------------------------------- 模板
HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>签到栈 · 旗舰演示版</title>
<style>
:root{
  --ink:#eef3ff;
  --muted:#93a1bf;
  --accent:#60a5fa;
  --ok:#34d399;
  --warn:#fbbf24;
  --bad:#fb7185;
  --glass:rgba(255,255,255,.05);
  --glass-line:rgba(255,255,255,.12);
  --r-lg:22px;
  --r-md:16px;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{
  margin:0;background:#04060d;color:var(--ink);
  font-family:"Inter","SF Pro Text","PingFang SC",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  -webkit-font-smoothing:antialiased;overflow-x:hidden;
}
#stars{position:fixed;inset:0;z-index:0;pointer-events:none}
body:after{
  content:"";position:fixed;inset:0;z-index:70;pointer-events:none;opacity:.028;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3'/%3E%3C/filter%3E%3Crect width='160' height='160' filter='url(%23n)'/%3E%3C/svg%3E");
}
.topglow{position:fixed;left:50%;top:-40vh;width:96vw;height:70vh;transform:translateX(-50%);
  z-index:0;pointer-events:none;filter:blur(80px);
  background:radial-gradient(ellipse at center,rgba(109,90,240,.42),transparent 68%)}
.progress{position:fixed;left:0;top:0;height:2px;width:0;z-index:80;
  background:linear-gradient(90deg,#34d399,#60a5fa,#a78bfa);
  box-shadow:0 0 16px rgba(96,165,250,.9);transition:width .12s linear}
.aurora{position:fixed;inset:-20%;z-index:0;pointer-events:none;filter:blur(96px);opacity:.72}
.aurora span{position:absolute;display:block;border-radius:50%}
.aurora .a1{width:54vw;height:54vw;left:-10vw;top:-16vw;background:radial-gradient(circle,rgba(139,92,246,.9),transparent 62%);animation:drift 26s ease-in-out infinite}
.aurora .a2{width:48vw;height:48vw;right:-8vw;top:4vw;background:radial-gradient(circle,rgba(34,211,238,.72),transparent 62%);animation:drift 32s ease-in-out infinite reverse}
.aurora .a3{width:42vw;height:42vw;left:30vw;bottom:-16vw;background:radial-gradient(circle,rgba(59,130,246,.8),transparent 62%);animation:drift 38s ease-in-out infinite}
@keyframes drift{0%,100%{transform:translate3d(0,0,0) scale(1)}50%{transform:translate3d(4vw,3vw,0) scale(1.12)}}

.dotnav{position:fixed;right:16px;top:50%;transform:translateY(-50%);z-index:65;
  display:flex;flex-direction:column;gap:16px;align-items:flex-end}
.dotnav a{display:flex;align-items:center;gap:10px;text-decoration:none;color:#b9c6e6;
  font-size:11px;letter-spacing:.08em;opacity:.85;transition:opacity .3s,color .3s}
.dotnav a span{padding:3px 9px;border-radius:999px;white-space:nowrap;
  border:1px solid transparent;background:transparent;
  opacity:0;transform:translateX(6px);
  transition:opacity .25s,transform .25s,background .25s,border-color .25s}
.dotnav a i{width:7px;height:7px;border-radius:50%;background:rgba(255,255,255,.35);
  transition:transform .3s,background .3s,box-shadow .3s}
.dotnav a.on{opacity:1;color:#dbe6ff}
.dotnav a.on i{background:#7dd3fc;transform:scale(1.5);box-shadow:0 0 14px #38bdf8}
.dotnav a:hover{opacity:1}
.dotnav a:hover span,.dotnav a:focus-visible span{opacity:1;transform:none;background:rgba(9,14,26,.92);
  border-color:var(--glass-line)}
.dotnav a:focus-visible{outline:2px solid #7dd3fc;outline-offset:4px;border-radius:999px}

.wrap{position:relative;z-index:1;max-width:1380px;margin:0 auto;padding:52px 30px 100px}

/* ---------- hero ---------- */
.hero{padding:40px 0 10px;position:relative;isolation:isolate}
.hero>*{position:relative;z-index:2}
.orb{position:absolute;left:-6%;top:-30%;width:min(520px,92vw);height:min(520px,92vw);border-radius:50%;
  background:radial-gradient(circle,rgba(96,165,250,.3),rgba(139,92,246,.14) 45%,transparent 68%);
  filter:blur(50px);z-index:0;animation:breathe 12s ease-in-out infinite}
@keyframes breathe{0%,100%{transform:scale(1);opacity:.85}50%{transform:scale(1.14);opacity:1}}
.horizon{position:absolute;left:0;right:0;bottom:-120px;height:420px;z-index:0;
  perspective:560px;overflow:hidden;pointer-events:none;
  -webkit-mask-image:linear-gradient(to bottom,transparent 0%,#000 24%,#000 66%,transparent 100%);
  mask-image:linear-gradient(to bottom,transparent 0%,#000 24%,#000 66%,transparent 100%)}
.hgrid{position:absolute;inset:36% -50% -60%;
  background-image:linear-gradient(rgba(96,165,250,.55) 1px,transparent 1px),
                   linear-gradient(90deg,rgba(96,165,250,.55) 1px,transparent 1px);
  background-size:64px 64px;transform:rotateX(76deg);transform-origin:bottom center;opacity:.42}
.eyebrow{
  display:inline-flex;align-items:center;gap:8px;padding:6px 14px;border-radius:999px;
  border:1px solid var(--glass-line);background:var(--glass);backdrop-filter:blur(12px);
  font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:var(--muted);
}
.eyebrow i{width:6px;height:6px;border-radius:50%;background:var(--ok);box-shadow:0 0 12px var(--ok);display:block}
h1.title{
  margin:22px 0 12px;font-size:clamp(40px,6.4vw,82px);line-height:1.02;letter-spacing:-.04em;font-weight:800;
  background:linear-gradient(100deg,#ffffff 0%,#c7d2fe 38%,#67e8f9 68%,#a78bfa 100%);
  -webkit-background-clip:text;background-clip:text;color:transparent;
}
h1.title span{display:inline-block;opacity:0;transform:translateY(28px) rotate(2deg);
  transition:opacity .8s cubic-bezier(.2,.8,.2,1),transform .8s cubic-bezier(.2,.8,.2,1)}
h1.title span.lit{opacity:1;transform:none}
.lede{max-width:670px;color:var(--muted);font-size:15px;line-height:1.78}
.hero-meta{display:flex;gap:10px;flex-wrap:wrap;margin-top:24px}
.meta-chip{
  padding:8px 14px;border-radius:999px;font-size:12.5px;color:var(--muted);
  border:1px solid var(--glass-line);background:var(--glass);backdrop-filter:blur(10px);
}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin:40px 0 0}
.kpi{padding:24px 22px;border-radius:var(--r-lg);border:1px solid var(--glass-line);
  background:linear-gradient(160deg,rgba(255,255,255,.075),rgba(255,255,255,.018));
  backdrop-filter:blur(18px) saturate(140%);position:relative;overflow:hidden}
.kpi:before{content:"";position:absolute;inset:0 auto auto 0;width:100%;height:1px;
  background:linear-gradient(90deg,transparent,rgba(255,255,255,.5),transparent)}
.kpi .k{font-size:12px;color:var(--muted);letter-spacing:.06em}
.kpi .v{margin-top:10px;font-size:36px;font-weight:800;letter-spacing:-.035em;
  font-variant-numeric:tabular-nums;background:linear-gradient(180deg,#fff,#b9c6e6);
  -webkit-background-clip:text;background-clip:text;color:transparent}
.kpi .s{margin-top:6px;font-size:11.5px;color:var(--muted)}

/* ---------- 通用区块 ---------- */
section{margin-top:76px;scroll-margin-top:40px}
.sec-head{display:flex;align-items:baseline;gap:14px;margin-bottom:24px}
.sec-head h2{margin:0;font-size:23px;letter-spacing:-.01em}
.sec-head .rule{flex:1;height:1px;background:linear-gradient(90deg,var(--glass-line),transparent)}
.sec-head .idx{font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums;
  padding:2px 8px;border:1px solid var(--glass-line);border-radius:999px}

/* ---------- 平台卡 ---------- */
.grid-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(236px,1fr));gap:18px}
.pcard{
  position:relative;padding:22px 20px 18px;border-radius:var(--r-lg);
  border:1px solid var(--glass-line);
  background:linear-gradient(165deg,rgba(255,255,255,.08),rgba(255,255,255,.015));
  backdrop-filter:blur(20px) saturate(150%);
  transform-style:preserve-3d;transition:transform .28s cubic-bezier(.2,.8,.2,1),box-shadow .28s,border-color .28s;
  overflow:hidden;
}
.pcard:hover{border-color:color-mix(in srgb,var(--accent) 55%,transparent);
  box-shadow:0 26px 60px -22px color-mix(in srgb,var(--accent) 70%,transparent)}
.pcard-glow{position:absolute;inset:-46% -20% auto;height:190px;pointer-events:none;
  background:radial-gradient(circle at 50% 0%,color-mix(in srgb,var(--accent) 62%,transparent),transparent 70%);
  opacity:.42;filter:blur(26px)}
.pcard-head{display:flex;align-items:center;gap:9px;position:relative}
.pcard-dot{width:8px;height:8px;border-radius:50%;background:var(--accent);
  box-shadow:0 0 14px var(--accent)}
.pcard-head h3{margin:0;font-size:14.5px;font-weight:650;letter-spacing:.01em}
.chip{margin-left:auto;font-size:11px;padding:3px 9px;border-radius:999px;
  border:1px solid rgba(52,211,153,.35);color:#6ee7b7;background:rgba(52,211,153,.1)}
.chip.warn{border-color:rgba(251,191,36,.35);color:#fcd34d;background:rgba(251,191,36,.1)}
.pcard-value{margin-top:18px;font-size:42px;font-weight:800;letter-spacing:-.05em;
  font-variant-numeric:tabular-nums;line-height:1}
.pcard-caption{margin-top:6px;font-size:11.5px;color:var(--muted)}
.pcard-spark{margin-top:14px;height:44px}
.spark{display:block;width:100%;height:44px;filter:drop-shadow(0 0 8px color-mix(in srgb,var(--accent) 45%,transparent))}
.pcard-track{margin-top:14px;height:5px;border-radius:999px;background:rgba(255,255,255,.08);overflow:hidden}
.pcard-track span{display:block;height:100%;border-radius:999px;
  background:var(--accent);
  background:linear-gradient(90deg,color-mix(in srgb,var(--accent) 45%,transparent),var(--accent));
  box-shadow:0 0 16px color-mix(in srgb,var(--accent) 70%,transparent);
  width:0;transition:width 1.4s cubic-bezier(.2,.8,.2,1)}
.pcard-foot{display:flex;justify-content:space-between;gap:10px;margin-top:14px;
  font-size:11px;color:var(--muted)}
.pcard-expire{color:#fcd34d}
.pcard-packs{white-space:nowrap}

/* ---------- 跑道环 ---------- */
.rings{display:grid;grid-template-columns:repeat(auto-fit,minmax(158px,1fr));gap:48px 20px;padding:0 9px}
.ring{
  position:relative;aspect-ratio:1;border-radius:50%;display:grid;place-items:center;
  background:conic-gradient(from -90deg,var(--tone) var(--deg),rgba(255,255,255,.065) 0);
  filter:drop-shadow(0 0 24px color-mix(in srgb,var(--tone) 42%,transparent));
}
.ring:after{content:"";position:absolute;inset:9px;border-radius:50%;background:#070b15;
  border:1px solid rgba(255,255,255,.07)}
.ring-ticks{position:absolute;inset:-9px;border-radius:50%;pointer-events:none;
  background:repeating-conic-gradient(from -90deg,rgba(255,255,255,.24) 0 .6deg,transparent .6deg 6deg);
  -webkit-mask:radial-gradient(circle,transparent 62%,#000 63%,#000 68%,transparent 69%);
  mask:radial-gradient(circle,transparent 62%,#000 63%,#000 68%,transparent 69%);
  opacity:.5}
.ring-hole{position:relative;z-index:1;text-align:center}
.ring-hole b{display:block;font-size:31px;font-weight:800;letter-spacing:-.04em;
  font-variant-numeric:tabular-nums}
.ring-hole small{font-size:11px;color:var(--muted)}
.ring-name{position:absolute;bottom:-26px;left:0;right:0;text-align:center;
  font-size:11.5px;color:var(--muted)}

/* ---------- 面板 ---------- */
.panel{padding:26px;border-radius:var(--r-lg);border:1px solid var(--glass-line);
  background:linear-gradient(165deg,rgba(255,255,255,.055),rgba(255,255,255,.012));
  backdrop-filter:blur(18px);position:relative;overflow:hidden}
.panel:before{content:"";position:absolute;inset:0 0 auto;height:1px;
  background:linear-gradient(90deg,transparent,rgba(255,255,255,.32),transparent)}

/* ---------- 趋势 ---------- */
.trend-wrap{position:relative;height:300px}
.tplot{position:relative;height:100%}
.trend{display:block;width:100%;height:100%;overflow:visible}
.trend-line{stroke-dasharray:3000;stroke-dashoffset:3000;animation:draw 2.4s .25s cubic-bezier(.3,.7,.3,1) forwards;
  filter:drop-shadow(0 0 12px rgba(96,165,250,.65))}
.trend-area{opacity:0;animation:fade 1.6s 1s ease forwards}
@keyframes draw{to{stroke-dashoffset:0}}
@keyframes fade{to{opacity:1}}
.tgrid{position:absolute;inset:0;pointer-events:none}
.tgrid i{position:absolute;left:0;right:0;height:1px;
  background:linear-gradient(90deg,rgba(255,255,255,.09),rgba(255,255,255,.03))}
.tgrid i:nth-child(1){top:12%}
.tgrid i:nth-child(2){top:34%}
.tgrid i:nth-child(3){top:56%}
.tgrid i:nth-child(4){top:78%}
.tdot{position:absolute;width:11px;height:11px;margin:-5.5px 0 0 -5.5px;border-radius:50%;
  background:#7dd3fc;box-shadow:0 0 0 3px rgba(125,211,252,.22),0 0 22px #38bdf8}
.tdot:after{content:"";position:absolute;inset:-9px;border-radius:50%;
  border:1px solid rgba(125,211,252,.55);animation:pulse 2.6s ease-out infinite}
@keyframes pulse{0%{transform:scale(.5);opacity:.9}100%{transform:scale(1.9);opacity:0}}
.tdot b{position:absolute;right:16px;top:-20px;font-size:12px;font-weight:700;
  white-space:nowrap;color:#e8f1ff;font-variant-numeric:tabular-nums}
.tx{display:flex;justify-content:space-between;margin-top:8px;font-size:11.5px;color:var(--muted)}

/* ---------- 雷达 ---------- */
.radar-panel{display:grid;grid-template-columns:minmax(0,1fr) 330px;gap:26px;align-items:center}
.radar-box{display:flex;flex-direction:column;align-items:center;gap:16px}
.radar{width:520px;max-width:100%;height:auto;flex:none}
.radar-shape{opacity:0;transform:scale(.55);transform-origin:210px 210px;
  transition:opacity .9s cubic-bezier(.2,.8,.2,1),transform .9s cubic-bezier(.2,.8,.2,1)}
.reveal.in .radar-shape{opacity:1;transform:none}
.radar-legend{display:flex;flex-wrap:wrap;gap:8px 20px;justify-content:center;
  font-size:12.5px;color:var(--muted)}
.radar-legend span{display:flex;align-items:center;gap:9px}
.radar-legend i{width:9px;height:9px;border-radius:3px;display:block}
.axis-list{list-style:none;margin:0;padding:0;display:grid;gap:14px}
.axis-list li{display:flex;align-items:center;gap:10px;padding:12px 14px;border-radius:14px;
  border:1px solid rgba(255,255,255,.07);background:rgba(255,255,255,.03);font-size:12.5px}
.axis-k{color:var(--muted);min-width:56px}
.axis-list i{width:7px;height:7px;border-radius:50%;flex:none}
.axis-list b{font-size:15px;font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.axis-list em{margin-left:auto;font-style:normal;color:var(--muted);font-size:11.5px}
.radar-note{margin-top:12px;font-size:11.5px;color:var(--muted);text-align:center}
.empty{padding:40px;text-align:center;color:var(--muted)}

/* ---------- 额度地形 ---------- */
.city-wrap{display:grid;grid-template-columns:minmax(0,1fr) 250px;gap:26px;align-items:center}
.city{overflow:hidden}
.city-svg{display:block;width:100%;height:auto}
.cbar{opacity:0;transform:translateY(26px);
  transition:opacity .7s cubic-bezier(.2,.8,.2,1),transform .7s cubic-bezier(.2,.8,.2,1);
  transition-delay:calc(var(--i) * 70ms)}
.reveal.in .cbar{opacity:1;transform:none}
.reveal.in .cbar:hover{transform:translateY(-14px)}
.cbar .cfront{transition:filter .3s}
.cbar:hover .cfront{filter:brightness(1.2)}
.city-legend{list-style:none;margin:0;padding:0;display:grid;gap:12px}
.city-legend li{display:flex;align-items:center;gap:10px;font-size:12.5px;color:var(--muted)}
.city-legend i{width:9px;height:9px;border-radius:3px;flex:none}
.city-legend span{min-width:96px}
.city-legend b{margin-left:auto;color:var(--ink);font-variant-numeric:tabular-nums;font-size:13.5px}

/* ---------- 到期 ---------- */
.expiry-wrap{display:grid;grid-template-columns:280px 1fr;gap:40px;align-items:center}
.donut{width:230px;height:230px;border-radius:50%;background:__DONUT__;
  position:relative;filter:drop-shadow(0 0 40px rgba(124,58,237,.35))}
.donut:after{content:"";position:absolute;inset:36px;border-radius:50%;background:#070b15;
  border:1px solid rgba(255,255,255,.07)}
.donut-hole{position:absolute;inset:0;display:grid;place-items:center;z-index:1;text-align:center}
.donut-hole b{display:block;font-size:28px;font-weight:800;letter-spacing:-.03em}
.donut-hole small{font-size:11px;color:var(--muted)}
.exp-list{list-style:none;margin:0;padding:0;display:grid;gap:14px}
.exp-list li{display:flex;align-items:center;gap:12px;font-size:13px;color:var(--muted);
  padding-bottom:12px;border-bottom:1px solid rgba(255,255,255,.055)}
.exp-list li:last-child{border-bottom:0;padding-bottom:0}
.exp-list i{width:9px;height:9px;border-radius:3px;flex:none}
.exp-list b{color:var(--ink);font-weight:600;min-width:110px}
.exp-list span{margin-left:auto;font-variant-numeric:tabular-nums}

/* ---------- 页脚 ---------- */
footer{margin-top:90px;padding-top:26px;border-top:1px solid var(--glass-line);
  display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;
  font-size:12px;color:var(--muted)}

/* ---------- 入场 ---------- */
.reveal{opacity:0;transform:translateY(28px);
  transition:opacity .85s cubic-bezier(.2,.8,.2,1),transform .85s cubic-bezier(.2,.8,.2,1)}
.reveal.in{opacity:1;transform:none}

@media(max-width:1100px){
  .radar-panel{grid-template-columns:1fr}
  .city-wrap{grid-template-columns:1fr}
  .dotnav{display:none}
}
@media(max-width:900px){
  .kpis{grid-template-columns:repeat(2,1fr)}
  .expiry-wrap{grid-template-columns:1fr;justify-items:center;text-align:center}
  .exp-list{width:100%}
  .exp-list b{min-width:0}
}
@media(max-width:560px){
  .wrap{padding:34px 18px 60px}
  .kpis{grid-template-columns:1fr}
  .pcard-value{font-size:36px}
}
@media(max-width:700px){
  /* 窄屏下等距柱体缩得太小，数值交给右侧图例，避免 SVG 文字糊成一团 */
  .cval{display:none}
}
@media(prefers-reduced-motion:reduce){
  *{animation:none!important;transition:none!important}
  html{scroll-behavior:auto!important}
  .reveal{opacity:1;transform:none}
  .radar-shape{opacity:1;transform:none}
  .cbar{opacity:1;transform:none}
  .trend-line{stroke-dashoffset:0}
  .trend-area{opacity:1}
}
@media print{
  .reveal{opacity:1;transform:none}
  .cbar{opacity:1;transform:none}
  .trend-line{stroke-dashoffset:0}
  .trend-area{opacity:1}
  .dotnav,.progress{display:none}
}
</style>
</head>
<body>
<div class="progress" id="progress"></div>
<canvas id="stars" aria-hidden="true"></canvas>
<div class="topglow"></div>
<div class="aurora"><span class="a1"></span><span class="a2"></span><span class="a3"></span></div>

<nav class="dotnav" id="dotnav" aria-label="页面章节导航">
  <a href="#top"><i></i><span>概览</span></a>
  <a href="#s1"><i></i><span>平台矩阵</span></a>
  <a href="#s2"><i></i><span>消耗跑道</span></a>
  <a href="#s3"><i></i><span>能力矩阵</span></a>
  <a href="#s4"><i></i><span>余额轨迹</span></a>
  <a href="#s5"><i></i><span>到期分布</span></a>
  <a href="#s6"><i></i><span>额度地形</span></a>
</nav>

<div class="wrap" id="top">
  <header class="hero">
    <div class="orb"></div>
    <div class="horizon"><div class="hgrid"></div></div>
    <div class="eyebrow"><i></i>Live snapshot · __DATE__</div>
    <h1 class="title" data-split>签到栈 · 健康与额度</h1>
    <p class="lede">
      五个 AI 平台的额度、跑道与到期，被压进一张自包含的页面里。
      下面每一个数字都来自本机真实快照，没有任何外部脚本或网络请求。
    </p>
    <div class="hero-meta">
      <span class="meta-chip">__OK__ / __TOTAL__ 平台在线</span>
      <span class="meta-chip">总余额 __BALANCE__</span>
      <span class="meta-chip">最短跑道 __SHORTEST__</span>
    </div>

    <div class="kpis">
      <div class="kpi reveal"><div class="k">总余额</div>
        <div class="v" data-count="__BALANCE_RAW__" data-digits="2">__BALANCE__</div>
        <div class="s">五个平台合计</div></div>
      <div class="kpi reveal"><div class="k">在线平台</div>
        <div class="v" data-count="__OK__" data-digits="0">__OK__</div>
        <div class="s">共 __TOTAL__ 个</div></div>
      <div class="kpi reveal"><div class="k">最短跑道</div>
        <div class="v" data-count="__SHORTEST_RAW__" data-digits="0">__SHORTEST_NUM__</div>
        <div class="s">按近 7 天日均消耗</div></div>
      <div class="kpi reveal"><div class="k">存量价值</div>
        <div class="v" style="font-size:28px">__QUANT__</div>
        <div class="s">按套餐单价估算</div></div>
    </div>
  </header>

  <section id="s1" aria-labelledby="sec-1">
    <div class="sec-head reveal"><span class="idx">01</span><h2 id="sec-1">平台矩阵</h2><div class="rule"></div></div>
    <div class="grid-cards">__CARDS__</div>
  </section>

  <section id="s2" aria-labelledby="sec-2">
    <div class="sec-head reveal"><span class="idx">02</span><h2 id="sec-2">消耗跑道</h2><div class="rule"></div></div>
    <div class="rings">__RINGS__</div>
  </section>

  <section id="s3" aria-labelledby="sec-3">
    <div class="sec-head reveal"><span class="idx">03</span><h2 id="sec-3">能力矩阵</h2><div class="rule"></div></div>
    <div class="panel reveal radar-panel">
      <div class="radar-box">
        __RADAR__
        <div class="radar-legend">__RADAR_LEGEND__</div>
        <div class="radar-note">四维已在平台间归一化，仅用于横向对比</div>
      </div>
      <ul class="axis-list">__AXIS_LEADERS__</ul>
    </div>
  </section>

  <section id="s4" aria-labelledby="sec-4">
    <div class="sec-head reveal"><span class="idx">04</span><h2 id="sec-4">余额轨迹</h2><div class="rule"></div></div>
    <div class="panel reveal">
      <div class="trend-wrap">
        <div class="tplot">
          <div class="tgrid"><i></i><i></i><i></i><i></i></div>
          __TREND__
          __TREND_DOT__
        </div>
      </div>
      <div class="tx">__DAY_LABELS__</div>
    </div>
  </section>

  <section id="s5" aria-labelledby="sec-5">
    <div class="sec-head reveal"><span class="idx">05</span><h2 id="sec-5">到期分布</h2><div class="rule"></div></div>
    <div class="panel reveal expiry-wrap">
      <div class="donut"><div class="donut-hole"><b>__EXPIRE_N__</b><small>个平台</small></div></div>
      <ul class="exp-list">__EXP_LIST__</ul>
    </div>
  </section>

  <section id="s6" aria-labelledby="sec-6">
    <div class="sec-head reveal"><span class="idx">06</span><h2 id="sec-6">额度地形</h2><div class="rule"></div></div>
    <div class="panel reveal city-wrap">
      <div class="city">__CITY_SVG__</div>
      <ul class="city-legend">__CITY_LEGEND__</ul>
    </div>
  </section>

  <footer>
    <span>只读快照 · 根目录 __ROOT__</span>
    <span>全部数据与样式内联，无外部依赖</span>
  </footer>
</div>

<script>
(function(){
  var reduced=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // ---------- 星空粒子 ----------
  var canvas=document.getElementById('stars');
  var ctx=canvas.getContext('2d');
  var stars=[], w=0, h=0, dpr=Math.min(window.devicePixelRatio||1,2);
  var mouse={x:0,y:0}, target={x:0,y:0};

  function resize(){
    w=canvas.width=Math.floor(innerWidth*dpr);
    h=canvas.height=Math.floor(innerHeight*dpr);
    canvas.style.width=innerWidth+'px';
    canvas.style.height=innerHeight+'px';
    var count=Math.round(innerWidth*innerHeight/4200);
    stars=[];
    for(var i=0;i<count;i++){
      var bright=Math.random()<.1;
      stars.push({
        x:Math.random()*w, y:Math.random()*h,
        r:(bright?Math.random()*1.1+1.7:Math.random()*1.1+.55)*dpr,
        a:bright?Math.random()*.2+.8:Math.random()*.42+.26,
        vy:(Math.random()*.14+.03)*dpr,
        global:bright,
        hue:Math.random()<.2?'rgba(167,139,250,':'rgba(190,215,255,'
      });
    }
    // 降级模式下没有 rAF 循环，尺寸变化后需立刻补画一帧，否则画布为空
    if(reduced){draw();}
  }
  function draw(){
    ctx.clearRect(0,0,w,h);
    ctx.globalCompositeOperation='lighter';
    for(var i=0;i<stars.length;i++){
      var s=stars[i];
      var cx=s.x+target.x*s.r*6, cy=s.y+target.y*s.r*6;
      if(s.global){
        ctx.beginPath();
        ctx.fillStyle=s.hue+(s.a*.16)+')';
        ctx.arc(cx,cy,s.r*3.4,0,6.2832);
        ctx.fill();
      }
      ctx.beginPath();
      ctx.fillStyle=s.hue+s.a+')';
      ctx.arc(cx,cy,s.r,0,6.2832);
      ctx.fill();
      if(!reduced){
        s.y-=s.vy;
        if(s.y<-4){s.y=h+4;s.x=Math.random()*w;}
      }
    }
    ctx.globalCompositeOperation='source-over';
    if(!reduced){requestAnimationFrame(draw);}
  }
  window.addEventListener('resize',resize);
  window.addEventListener('mousemove',function(e){
    target.x=(e.clientX/innerWidth-.5)*.6;
    target.y=(e.clientY/innerHeight-.5)*.6;
  });
  resize(); draw();

  // ---------- 滚动进度 ----------
  var bar=document.getElementById('progress');
  function paintProgress(){
    var doc=document.documentElement;
    var max=doc.scrollHeight-doc.clientHeight;
    bar.style.width=(max>0?(doc.scrollTop/max*100):0)+'%';
  }
  window.addEventListener('scroll',paintProgress,{passive:true});
  window.addEventListener('resize',paintProgress);
  paintProgress();

  // ---------- 标题逐字入场 ----------
  var title=document.querySelector('[data-split]');
  if(title&&!reduced){
    var text=title.textContent.trim();
    title.textContent='';
    for(var i=0;i<text.length;i++){
      var span=document.createElement('span');
      span.textContent=text[i]===' '?'\\u00a0':text[i];
      span.style.transitionDelay=(160+i*36)+'ms';
      title.appendChild(span);
    }
    requestAnimationFrame(function(){
      requestAnimationFrame(function(){
        var spans=title.querySelectorAll('span');
        for(var k=0;k<spans.length;k++){spans[k].classList.add('lit');}
      });
    });
  }

  // ---------- 数字滚动 ----------
  function animateCount(el){
    if(el.dataset.done){return;}
    el.dataset.done='1';
    var target=parseFloat(el.dataset.count||'0');
    var digits=parseInt(el.dataset.digits||'0',10);
    if(!isFinite(target)){el.textContent='—';return;}
    if(reduced){el.textContent=target.toLocaleString('zh-CN',{minimumFractionDigits:digits,maximumFractionDigits:digits});return;}
    var start=performance.now(), dur=1500;
    function step(now){
      var p=Math.min(1,(now-start)/dur);
      var eased=1-Math.pow(1-p,3);
      el.textContent=(target*eased).toLocaleString('zh-CN',{minimumFractionDigits:digits,maximumFractionDigits:digits});
      if(p<1){requestAnimationFrame(step);}
    }
    requestAnimationFrame(step);
  }

  // ---------- 滚动入场 ----------
  var reveals=document.querySelectorAll('.reveal');
  if('IntersectionObserver' in window){
    var io=new IntersectionObserver(function(entries){
      entries.forEach(function(entry){
        if(entry.isIntersecting){
          var delay=entry.target.style.getPropertyValue('--delay')||'0ms';
          setTimeout(function(){entry.target.classList.add('in');},parseInt(delay)||0);
          io.unobserve(entry.target);
        }
      });
    },{rootMargin:'0px 0px -12% 0px',threshold:.12});
    reveals.forEach(function(el){io.observe(el);});
  }else{
    reveals.forEach(function(el){el.classList.add('in');});
  }
  document.querySelectorAll('.kpi .v[data-count]').forEach(animateCount);
  document.querySelectorAll('.pcard-value[data-count]').forEach(animateCount);

  // ---------- 平台卡进度条 ----------
  requestAnimationFrame(function(){
    requestAnimationFrame(function(){
      document.querySelectorAll('.pcard-track span').forEach(function(el){
        el.style.width=el.getAttribute('data-w')||el.style.width;
      });
    });
  });

  // ---------- 侧边导航联动 ----------
  var links=[].slice.call(document.querySelectorAll('.dotnav a'));
  var targets=links.map(function(a){return document.querySelector(a.getAttribute('href'));});
  function paintNav(){
    var mid=innerHeight*.42, best=0;
    for(var i=0;i<targets.length;i++){
      var el=targets[i];
      if(el&&el.getBoundingClientRect().top<=mid){best=i;}
    }
    links.forEach(function(a,i){a.classList.toggle('on',i===best);});
  }
  window.addEventListener('scroll',paintNav,{passive:true});
  window.addEventListener('resize',paintNav);
  paintNav();

  // ---------- 卡片 3D 倾斜 ----------
  if(!reduced){
    document.querySelectorAll('[data-tilt]').forEach(function(card){
      card.addEventListener('mousemove',function(e){
        var r=card.getBoundingClientRect();
        var px=(e.clientX-r.left)/r.width-.5;
        var py=(e.clientY-r.top)/r.height-.5;
        card.style.transform='perspective(900px) rotateX('+(-py*7).toFixed(2)+'deg) rotateY('+(px*9).toFixed(2)+'deg) translateY(-4px)';
      });
      card.addEventListener('mouseleave',function(){
        card.style.transform='';
      });
    });
  }
})();
</script>
</body>
</html>"""

# 到期列表
exp_rows = []
for name, days, amount, accent in expiry_items:
    exp_rows.append(
        '<li><i style="background:%s;box-shadow:0 0 10px %s"></i><b>%s</b>'
        '<span>%d 天后 · %s</span></li>'
        % (accent, accent, name, max(0, int(round(days))), fmt(amount)))
exp_list = "".join(exp_rows) or '<li>暂无到期数据</li>'

html = (HTML
        .replace("__DATE__", date_text)
        .replace("__OK__", str(ok_count))
        .replace("__TOTAL__", str(len(rows)))
        .replace("__BALANCE_RAW__", "%.2f" % total_balance if rows else "")
        .replace("__BALANCE__", fmt(total_balance) if rows else "—")
        .replace("__SHORTEST_RAW__", "" if shortest_days is None else str(shortest_days))
        .replace("__SHORTEST_NUM__", "—" if shortest_days is None else str(shortest_days))
        .replace("__SHORTEST__", "—" if shortest_days is None else "%d 天" % shortest_days)
        .replace("__QUANT__", quant_total or "—")
        .replace("__CARDS__", platform_cards)
        .replace("__RINGS__", runway_cards)
        .replace("__TREND_DOT__", trend_dot)
        .replace("__DAY_LABELS__", day_labels)
        .replace("__TREND__", trend_svg)
        .replace("__RADAR__", radar_svg)
        .replace("__RADAR_LEGEND__", radar_legend)
        .replace("__AXIS_LEADERS__", axis_leaders)
        .replace("__DONUT__", donut)
        .replace("__EXP_LIST__", exp_list)
        .replace("__EXPIRE_N__", str(len(expiry_items)))
        .replace("__CITY_SVG__", city_svg)
        .replace("__CITY_LEGEND__", city_legend)
        .replace("__ROOT__", os.path.basename(ROOT)))

out_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(EXAMPLES, "showcase.html")
with io.open(out_path, "w", encoding="utf-8", newline="\n") as fh:
    fh.write(html)
print("showcase=" + out_path)
print("bytes=%d" % len(html.encode("utf-8")))

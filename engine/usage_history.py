#!/usr/bin/env python3
"""Local snapshot history for credit consumption across all platforms.

The online APIs expose cumulative `used` per platform, not per-request logs.
This module appends one compact snapshot per detailed query and derives
interval consumption by differencing.

Two counters per platform:
  `used`       sum of `used` over *active* packs (legacy). It falls back when a
               pack is depleted/expired, so a negative delta can't be trusted.
  `used_cum`   cumulative consumption tracked per pack by `pack_state` (new).
               Monotonic; preferred whenever both ends of an interval have it.
  `granted_cum` cumulative credits obtained (new packs, top-ups, MiniMax refills).

Legacy records without the `*_cum` fields keep the old behaviour: a decrease in
`used` is treated as a cycle reset and that interval is excluded from consumption.
"""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HISTORY = HERE / "reports" / ".usage-history.jsonl"
TZ_CN = timezone(timedelta(hours=8))
KEEP_DAYS = 90
MAX_RECORDS = 5000

# 每条记录内联 "v" 字段；无 v 视为 v1（历史记录），不做迁移。
# 读取端跳过 v > 当前版本的行，防止旧代码/旧页面误读新 schema。
SCHEMA_VERSION = 2


def _ts(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_CN)
    return dt.astimezone(TZ_CN)


def _opt_float(value):
    """float or None; rejects NaN/inf so counters stay ordered."""
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        return None
    return parsed


def _point(moment, row):
    """Series point: (moment, used, remaining, used_cum, granted_cum)."""
    return (moment, float(row.get("used") or 0), row.get("remaining"),
            _opt_float(row.get("used_cum")), _opt_float(row.get("granted_cum")))


def _interval_detail(p0, p1):
    """Consumption / earned between two consecutive snapshots.

    Returns (consumption, earned, measured, estimated, balance_delta).
    `measured` is False when nothing can be said about the consumption; such
    intervals are excluded from burn-rate sums. `estimated` is True when the
    number came from the balance identity instead of a counter — for legacy
    records (before pack-level tracking) the `used` sum is unreliable whenever a
    pack is depleted mid-interval: its `used` simply vanishes, so Δused can be
    far below the real consumption (or negative). The balance drop is the
    better estimate there.
    """
    _, used0, rem0, cum0, grant0 = p0
    _, used1, rem1, cum1, grant1 = p1
    delta = used1 - used0
    balance = None
    if rem0 is not None and rem1 is not None:
        balance = float(rem1) - float(rem0)
    if grant0 is not None and grant1 is not None:
        earned = max(0.0, grant1 - grant0)
    else:
        earned = max(0.0, delta + balance) if balance is not None else 0.0
    if cum0 is not None and cum1 is not None and cum1 >= cum0:
        return cum1 - cum0, earned, True, False, balance
    if delta >= 0:
        if balance is not None and balance < 0 and -balance > delta:
            # 区间里有包被用完离开有效列表：Δused 少记了它们，余额差更接近真实消耗
            return -balance, earned, True, True, balance
        return delta, earned, True, False, balance
    if balance is not None and balance < 0:
        return -balance, earned, True, True, balance   # 旧口径丢掉的区间：按余额差估算
    return 0.0, earned, False, False, balance


def _interval(p0, p1):
    return _interval_detail(p0, p1)[:3]


def _balance_delta(points, since):
    """remaining(last) − remaining(baseline) for a window starting at `since`.

    baseline = the last snapshot before `since` (so the whole window is
    covered); when the history only starts inside the window, the first
    snapshot in it is used. None when neither has a remaining value.
    """
    baseline = None
    for point in points:
        if point[0] < since:
            baseline = point[2]
    if baseline is None:
        for point in points:
            if point[0] >= since:
                baseline = point[2]
                break
    last = points[-1][2] if points else None
    if baseline is None or last is None:
        return None
    return float(last) - float(baseline)


def load(path=None):
    rows = []
    target = Path(path) if path else HISTORY
    if not target.is_file():
        return rows
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or not _ts(entry.get("generated_at")):
            continue
        version = entry.get("v", 1)
        if isinstance(version, bool) or not isinstance(version, int):
            version = 1  # 非法版本按 legacy 处理
        if version > SCHEMA_VERSION:
            continue  # 更新 schema 写的行，旧读取端跳过
        rows.append(entry)
    rows.sort(key=lambda entry: _ts(entry["generated_at"]))
    return rows


def _prune():
    rows = load()
    if not rows:
        return
    cutoff = datetime.now(TZ_CN) - timedelta(days=KEEP_DAYS)
    kept = [entry for entry in rows if _ts(entry["generated_at"]) >= cutoff]
    if len(kept) > MAX_RECORDS:
        kept = kept[-MAX_RECORDS:]
    if len(kept) == len(rows):
        return
    tmp = HISTORY.with_name(HISTORY.name + ".tmp")
    tmp.write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
                  for entry in kept) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, HISTORY)


def append_snapshot(payload):
    """Append one successful online snapshot; callers treat errors as non-fatal."""
    generated = payload.get("generated_at") or datetime.now(TZ_CN).isoformat(timespec="seconds")
    platforms = []
    for row in payload.get("platforms") or []:
        if row.get("status") != "ok" or row.get("used") is None:
            continue
        entry = {
            "platform": row.get("platform"),
            "remaining": row.get("remaining"),
            "used": row.get("used"),
            "total": row.get("total"),
            "expire_at": row.get("expire_at"),
        }
        # 新口径计数器（pack_state 产出）；旧记录没有这两个字段，读取端按旧口径回退。
        for key in ("used_cum", "granted_cum"):
            value = _opt_float(row.get(key))
            if value is not None:
                entry[key] = round(value, 4)
        platforms.append(entry)
    if not platforms:
        return
    rows = load()
    if rows and rows[-1].get("generated_at") == generated:
        return
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    entry = {"v": SCHEMA_VERSION, "generated_at": generated, "platforms": platforms}
    with HISTORY.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
    _prune()


def _series(history):
    series = {}
    for entry in history or []:
        moment = _ts(entry.get("generated_at"))
        if not moment:
            continue
        for row in entry.get("platforms") or []:
            if not row.get("platform") or row.get("used") is None:
                continue
            series.setdefault(row["platform"], []).append(_point(moment, row))
    for points in series.values():
        points.sort(key=lambda point: point[0])
    return series


def total_consumption(history=None):
    """全量历史差分累计（估算），供报告"累计已用"使用，不采用平台自报值。

    逐区间使用与 summarize 相同的 `_interval_detail` 口径：
    - 追踪期（两端都有 used_cum）：用计数器增量，精确；
    - 更早的 legacy 区间：Δused 与余额差取大者，标记为估算；
    - 无法判断的区间（used 回落且余额未降）跳过。
    返回 {平台: {"total", "intervals", "estimated_intervals", "start"}}，
    start 为该平台最早一条快照的日期（YYYY-MM-DD）。
    """
    series = _series(history)
    out = {}
    for name, points in series.items():
        deduped = []
        for point in points:
            if deduped and deduped[-1][0] == point[0]:
                deduped[-1] = point
            else:
                deduped.append(point)
        if not deduped:
            continue
        total = 0.0
        intervals = 0
        estimated = 0
        for p0, p1 in zip(deduped, deduped[1:]):
            consumption, _, trusted, estimated_interval, _ = _interval_detail(p0, p1)
            if not trusted:
                continue
            total += consumption
            intervals += 1
            estimated += 1 if estimated_interval else 0
        out[name] = {
            "total": round(total, 2),
            "intervals": intervals,
            "estimated_intervals": estimated,
            "start": deduped[0][0].strftime("%Y-%m-%d"),
        }
    return out


def summarize(platforms, history=None, generated_at=None, now=None):
    """Return per-platform cumulative and interval consumption stats."""
    now = now or datetime.now(TZ_CN)
    current = {row.get("platform"): row for row in platforms or []
               if row.get("status") == "ok"}
    series = _series(history if history is not None else load())

    # A render-only run may not have gone through append_snapshot yet.
    moment = _ts(generated_at)
    if moment:
        for name, row in current.items():
            points = series.setdefault(name, [])
            if points and points[-1][0] >= moment:
                continue
            points.append(_point(moment, row))

    cutoff = now - timedelta(days=7)
    cutoff_30 = now - timedelta(days=30)
    stats = {}
    for name, points in series.items():
        points.sort(key=lambda point: point[0])
        deduped = []
        for point in points:
            if deduped and deduped[-1][0] == point[0]:
                deduped[-1] = point
            else:
                deduped.append(point)
        points = deduped
        if not points:
            continue
        last_ts, last_used, last_remaining = points[-1][:3]
        last_delta = None
        last_hours = None
        last_reset = False
        if len(points) >= 2:
            prev_ts = points[-2][0]
            last_hours = max(0.0, (last_ts - prev_ts).total_seconds() / 3600.0)
            consumption, _, measured, _, _ = _interval_detail(points[-2], points[-1])
            if measured:
                last_delta = consumption
            else:
                last_reset = True

        total_7d = 0.0
        hours_7d = 0.0
        measured = 0
        estimated_7d = 0
        total_30d = 0.0
        hours_30d = 0.0
        measured_30 = 0
        estimated_30d = 0
        for p0, p1 in zip(points, points[1:]):
            if p0[0] < cutoff_30:
                continue
            consumption, _, trusted, estimated, _ = _interval_detail(p0, p1)
            if not trusted:
                continue
            duration = max(0.0, (p1[0] - p0[0]).total_seconds() / 3600.0)
            total_30d += consumption
            hours_30d += duration
            measured_30 += 1
            estimated_30d += 1 if estimated else 0
            if p0[0] >= cutoff:
                total_7d += consumption
                hours_7d += duration
                measured += 1
                estimated_7d += 1 if estimated else 0

        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        today_total = 0.0
        today_earned = 0.0
        today_measured = 0
        today_crosses = False
        today_estimated = 0
        for p0, p1 in zip(points, points[1:]):
            if p1[0] < day_start:
                continue
            consumption, earned, trusted, estimated, _ = _interval_detail(p0, p1)
            if earned > 0:
                # 获取 = 新包 / 补满 / 充值；余额真的回来了才计入。
                today_earned += earned
            if not trusted:
                continue
            today_total += consumption
            today_measured += 1
            today_estimated += 1 if estimated else 0
            if p0[0] < day_start:
                today_crosses = True

        daily = None
        if measured and hours_7d >= 24.0:
            daily = total_7d / (hours_7d / 24.0)
        remaining = last_remaining
        if name in current and current[name].get("remaining") is not None:
            remaining = current[name].get("remaining")
        days_left = None
        if daily and daily > 0 and remaining is not None:
            days_left = float(remaining) / daily

        stats[name] = {
            "used": last_used,
            "remaining": remaining,
            "last_delta": last_delta,
            "last_hours": last_hours,
            "last_reset": last_reset,
            "today": today_total if today_measured else None,
            "today_earned": today_earned if today_measured else None,
            "today_net": (today_earned - today_total) if today_measured else None,
            "today_measured": today_measured,
            "today_crosses": today_crosses,
            "today_estimated": today_estimated,
            "today_balance_delta": _balance_delta(points, day_start),
            "seven_day": total_7d if measured else None,
            "seven_hours": hours_7d,
            "seven_day_estimated": estimated_7d,
            "seven_day_balance_delta": _balance_delta(points, cutoff),
            "thirty_day": total_30d if measured_30 else None,
            "thirty_hours": hours_30d,
            "thirty_day_estimated": estimated_30d,
            "thirty_day_balance_delta": _balance_delta(points, cutoff_30),
            "daily": daily,
            "days_left": days_left,
            "samples": len(points),
            "last_ts": last_ts.isoformat(timespec="seconds"),
        }
    return stats


def window_stats(platforms, history=None, generated_at=None, now=None, days=3):
    """Per-platform earned/used/net totals for the last N calendar days."""
    now = now or datetime.now(TZ_CN)
    current = {row.get("platform"): row for row in platforms or []
               if row.get("status") == "ok"}
    series = _series(history if history is not None else load())
    moment = _ts(generated_at)
    if moment:
        for name, row in current.items():
            points = series.setdefault(name, [])
            if points and points[-1][0] >= moment:
                continue
            points.append(_point(moment, row))

    end_day = now.date()
    start_day = end_day - timedelta(days=max(1, days) - 1)
    day_keys = [(start_day + timedelta(days=i)).isoformat()
                for i in range(max(1, days))]
    result = {}
    for name, points in series.items():
        points.sort(key=lambda point: point[0])
        deduped = []
        for point in points:
            if deduped and deduped[-1][0] == point[0]:
                deduped[-1] = point
            else:
                deduped.append(point)
        buckets = {key: {"earned": 0.0, "used": 0.0, "measured": False}
                   for key in day_keys}
        estimated = 0
        for p0, p1 in zip(deduped, deduped[1:]):
            day = p1[0].date()
            if day < start_day or day > end_day:
                continue
            bucket = buckets[day.isoformat()]
            consumption, earned, trusted, est, _ = _interval_detail(p0, p1)
            if trusted:
                bucket["used"] += consumption
                bucket["measured"] = True
                estimated += 1 if est else 0
            if earned > 0:
                bucket["earned"] += earned
                bucket["measured"] = True

        day_rows = []
        measured_days = 0
        for key in day_keys:
            bucket = buckets[key]
            if bucket["measured"]:
                measured_days += 1
                day_rows.append({
                    "day": key,
                    "earned": bucket["earned"],
                    "used": bucket["used"],
                    "net": bucket["earned"] - bucket["used"],
                })
            else:
                day_rows.append({"day": key, "earned": None,
                                 "used": None, "net": None})
        if not measured_days:
            continue
        result[name] = {
            "earned": sum(row["earned"] for row in day_rows
                          if row["earned"] is not None),
            "used": sum(row["used"] for row in day_rows
                        if row["used"] is not None),
            "net": sum(row["net"] for row in day_rows
                       if row["net"] is not None),
            "measured_days": measured_days,
            "days": day_rows,
            "estimated": estimated,
            "balance_delta": _balance_delta(deduped, datetime.combine(start_day, datetime.min.time(), tzinfo=TZ_CN)),
        }
    return result


def daily_series(platforms, history=None, generated_at=None, now=None, days=30):
    """Return per-day consumption and balance series for the trend charts."""
    now = now or datetime.now(TZ_CN)
    current = {row.get("platform"): row for row in platforms or []
               if row.get("status") == "ok"}
    history = history if history is not None else load()
    series = _series(history)
    moment = _ts(generated_at)
    if moment:
        for name, row in current.items():
            points = series.setdefault(name, [])
            if not points or points[-1][0] < moment:
                points.append(_point(moment, row))

    end_day = now.date()
    start_day = end_day - timedelta(days=max(1, days) - 1)
    day_keys = [(start_day + timedelta(days=i)).isoformat() for i in range(days)]
    by_platform = {}
    totals = [0.0] * days
    measured = [False] * days
    measured_totals = [0.0] * days
    estimated_by_platform = {}
    estimated_totals = [0.0] * days
    estimated_days = [False] * days
    start_by_platform = {}
    for name, row in current.items():
        starts = []
        for pack in row.get("packs") or []:
            start = _ts(pack.get("start_at"))
            if not start:
                expiry = _ts(pack.get("expire_at"))
                if expiry:
                    start = expiry - timedelta(days=30)
            if start:
                starts.append(start)
        if not starts:
            expiry = _ts(row.get("expire_at"))
            if expiry:
                starts.append(expiry - timedelta(days=30))
        if starts:
            start_by_platform[name] = min(starts)

    for name, points in series.items():
        points.sort(key=lambda point: point[0])
        deduped = []
        for point in points:
            if deduped and deduped[-1][0] == point[0]:
                deduped[-1] = point
            else:
                deduped.append(point)
        if not deduped:
            continue
        values = [0.0] * days
        for p0, p1 in zip(deduped, deduped[1:]):
            day = p1[0].date()
            if day < start_day or day > end_day:
                continue
            consumption, _, trusted = _interval(p0, p1)
            if not trusted:
                continue
            index = (day - start_day).days
            values[index] += consumption
            totals[index] += consumption
            measured_totals[index] += consumption
            measured[index] = True

        first_ts, first_used, _ = deduped[0][:3]
        start_dt = start_by_platform.get(name)
        if start_dt and first_used > 0:
            first_day = first_ts.date()
            period_start = start_dt.date()
            total_days = (first_day - period_start).days
            if total_days > 0:
                rate = first_used / total_days
                visible_start = max(period_start, start_day)
                start_index = max(0, (visible_start - start_day).days)
                end_index = min(days, (first_day - start_day).days)
                estimated = [0.0] * days
                for index in range(start_index, end_index):
                    estimated[index] += rate
                    values[index] += rate
                    totals[index] += rate
                    estimated_totals[index] += rate
                    estimated_days[index] = True
                estimated_by_platform[name] = estimated
        by_platform[name] = values

    balance_by_day = {}
    balance_by_platform_day = {}
    ordered = sorted(history, key=lambda entry: _ts(entry.get("generated_at")) or now)
    for entry in ordered:
        moment_in = _ts(entry.get("generated_at"))
        if not moment_in:
            continue
        day = moment_in.date()
        if day < start_day or day > end_day:
            continue
        total = 0.0
        day_rows = balance_by_platform_day.setdefault(day, {})
        for row in entry.get("platforms") or []:
            if row.get("remaining") is None:
                continue
            try:
                value = float(row["remaining"])
            except (TypeError, ValueError):
                continue
            total += value
            name = row.get("platform")
            if name:
                day_rows[name] = value
        balance_by_day[day] = total
    if moment and start_day <= moment.date() <= end_day:
        today_rows = balance_by_platform_day.setdefault(moment.date(), {})
        balance_by_day[moment.date()] = sum(
            float(row.get("remaining") or 0)
            for row in current.values() if row.get("remaining") is not None)
        for name, row in current.items():
            if row.get("remaining") is not None and name:
                today_rows[name] = float(row["remaining"])

    # 分平台余额：按采样日取值，缺失日期沿用上一次的值（折线不插值、不回填）
    names = []
    for row in platforms or []:
        name = row.get("platform")
        if name and name not in names:
            names.append(name)
    for day in sorted(balance_by_platform_day):
        for name in balance_by_platform_day[day]:
            if name not in names:
                names.append(name)
    balance_by_platform = {}
    for name in names:
        values = []
        last = None
        for index in range(days):
            value = balance_by_platform_day.get(start_day + timedelta(days=index), {}).get(name)
            if value is not None:
                last = value
            values.append(last)
        if any(value is not None for value in values):
            balance_by_platform[name] = values

    balance = [balance_by_day.get(start_day + timedelta(days=i)) for i in range(days)]
    measured_days = sum(1 for flag in measured if flag)
    return {
        "days": day_keys,
        "start": start_day.isoformat(),
        "end": end_day.isoformat(),
        "by_platform": by_platform,
        "estimated_by_platform": estimated_by_platform,
        "totals": totals,
        "estimated_totals": estimated_totals,
        "measured": measured,
        "estimated_days": estimated_days,
        "measured_days": measured_days,
        "estimated_days_count": sum(1 for flag in estimated_days if flag),
        "total_7d": sum(measured_totals[-7:]) if any(measured[-7:]) else None,
        "total_30d": sum(measured_totals) if measured_days else None,
        "estimated_total": sum(estimated_totals),
        "balance": balance,
        "balance_by_platform": balance_by_platform,
    }


def period_compare(platforms=None, history=None, generated_at=None, now=None,
                   windows=(7, 30)):
    """本期 vs 上期消耗（同长度窗口，跨平台原始积分相加）。

    沿用 daily_series 的差分口径：只有可信区间计入，估算段不计入对比。
    """
    now = now or datetime.now(TZ_CN)
    history = history if history is not None else load()
    series = _series(history)
    moment = _ts(generated_at)
    if moment:
        for row in platforms or []:
            if row.get("status") != "ok":
                continue
            name = row.get("platform")
            points = series.setdefault(name, [])
            if not points or points[-1][0] < moment:
                points.append(_point(moment, row))

    results = {}
    for window in windows:
        current_start = now - timedelta(days=window)
        previous_start = now - timedelta(days=2 * window)
        current = previous = 0.0
        seen_current = seen_previous = False
        for points in series.values():
            points.sort(key=lambda point: point[0])
            deduped = []
            for point in points:
                if deduped and deduped[-1][0] == point[0]:
                    deduped[-1] = point
                else:
                    deduped.append(point)
            for p0, p1 in zip(deduped, deduped[1:]):
                consumption, _, trusted = _interval(p0, p1)
                if not trusted:
                    continue
                stamp = p1[0]
                if current_start < stamp <= now:
                    current += consumption
                    seen_current = True
                elif previous_start < stamp <= current_start:
                    previous += consumption
                    seen_previous = True
        results[window] = {
            "current": current if seen_current else None,
            "previous": previous if seen_previous else None,
        }
    return results

#!/usr/bin/env python3
"""Runway forecast and expiry governance for credit packs.

Read-only: reads the online snapshot plus local usage history. It never
claims credits, never refreshes tokens and never writes platform data.
"""

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TZ_CN = timezone(timedelta(hours=8))
DEFAULT_ONLINE = HERE / "reports" / ".online.json"
PLATFORMS = ["WorkBuddy", "Qoder CN", "Qoder Intl", "MiniMax Code", "Trae CN"]
FAR = datetime(9999, 12, 31, tzinfo=TZ_CN)


def num(value, default=None):
    """Parse a number; NaN/inf (e.g. the strings "nan"/"inf") fall back to default."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _from_ts(stamp):
    """Unix seconds → datetime; sentinel/overflow stamps → None instead of OSError."""
    try:
        return datetime.fromtimestamp(stamp, TZ_CN)
    except (OSError, OverflowError, ValueError):
        return None


def dt(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        stamp = float(value)
        if stamp > 100000000000:
            stamp /= 1000.0
        return _from_ts(stamp)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        # str.isdigit() also accepts Unicode digits such as "²", which float() rejects.
        try:
            stamp = float(text)
        except ValueError:
            return None
        if stamp > 100000000000:
            stamp /= 1000.0
        return _from_ts(stamp)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z",
                    "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ_CN)
    return parsed.astimezone(TZ_CN)


def iso(moment):
    return moment.astimezone(TZ_CN).strftime("%Y-%m-%d %H:%M") if moment else None


def days_left(expiry, now):
    if not expiry:
        return None
    return round((expiry - now).total_seconds() / 86400, 1)


def within_window(pack, now, window):
    """Whether a pack falls inside the given day window.

    Uses the same day count the platform cards show (ceil(days_left)), so a
    pack labelled "3 天过期" on a card is also counted in the 3-day column.
    """
    expiry = pack.get("expire")
    if not expiry:
        return False
    remaining = days_left(expiry, now)
    return remaining is not None and remaining <= window


def packs_for(row, now):
    """Return remaining packs with an effective expiry for FEFO simulation."""
    rows = []
    for index, pack in enumerate(row.get("packs") or [], 1):
        remaining = num(pack.get("remaining"), 0.0) or 0.0
        if remaining <= 0:
            continue
        expiry = dt(pack.get("expire_at"))
        if expiry is None:
            fallback = num(pack.get("days_left"))
            if fallback is not None:
                expiry = now + timedelta(days=max(0.0, fallback))
        # 周期刷新额度不作为跑道最晚到期的约束：expire 置空后它在 FEFO 里最后消耗、
        # 永不作废；其余额仍随平台 balance 进入消耗跑道，
        # 其当前周期余额在 analyze 中单独计入 3/7/15/30 到期量。
        if not pack.get("count_for_expiry", True):
            expiry = None
        rows.append({
            "label": pack.get("label") or "包 #%d" % index,
            "kind": pack.get("kind") or "",
            "remaining": remaining,
            "expire": expiry,
        })
    rows.sort(key=lambda item: (item["expire"] is None,
                                item["expire"] or FAR, item["label"]))
    return rows


def cycle_packs_for(row, now):
    """当前周期额度按“本周期的一笔一次性包”计入 3/7/15/30 到期量。"""
    rows = []
    for pack in row.get("packs") or []:
        if pack.get("count_for_expiry", True):
            continue
        remaining = num(pack.get("remaining"), 0.0) or 0.0
        if remaining <= 0:
            continue
        expiry = dt(pack.get("expire_at"))
        if expiry is None:
            fallback = num(pack.get("days_left"))
            if fallback is not None:
                expiry = now + timedelta(days=max(0.0, fallback))
        if expiry is None or expiry <= now:
            continue
        rows.append({"remaining": remaining, "expire": expiry})
    return rows


def burn_rate(stats):
    """Prefer the measured 7-day daily average, then the 30-day average."""
    daily = num((stats or {}).get("daily"))
    if daily is not None and daily > 0:
        return daily, "7d"
    seven = num((stats or {}).get("seven_day"))
    hours = num((stats or {}).get("seven_hours"), 0.0) or 0.0
    if seven is not None and seven > 0 and hours >= 24:
        return seven / (hours / 24.0), "7d_raw"
    thirty = num((stats or {}).get("thirty_day"))
    hours30 = num((stats or {}).get("thirty_hours"), 0.0) or 0.0
    if thirty is not None and thirty > 0 and hours30 >= 24:
        return thirty / (hours30 / 24.0), "30d"
    return 0.0, "none"


def simulate(packs, burn, days, now):
    """FEFO simulation: expire first, then consume at the measured burn."""
    state = [dict(pack) for pack in packs]
    waste_total = 0.0
    waste_at = {}
    for pack in state:
        if pack["remaining"] > 0 and pack["expire"] and pack["expire"] <= now:
            waste_total += pack["remaining"]
            pack["remaining"] = 0.0
    for day in range(1, days + 1):
        moment = now + timedelta(days=day)
        for pack in state:
            if pack["remaining"] > 0 and pack["expire"] and pack["expire"] <= moment:
                waste_total += pack["remaining"]
                pack["remaining"] = 0.0
        need = burn
        for pack in sorted(state, key=lambda item: (
                item["expire"] is None, item["expire"] or FAR)):
            if need <= 0:
                break
            if pack["remaining"] <= 0:
                continue
            take = min(pack["remaining"], need)
            pack["remaining"] -= take
            need -= take
        if day in (7, 15, 30):
            waste_at[day] = waste_total
    return {
        "waste": waste_at,
        "waste_total": waste_total,
        "remaining": sum(pack["remaining"] for pack in state),
    }


def analyze(online_rows, usage_stats=None, now=None, days=30):
    """Return per-platform runway and FEFO waste forecast."""
    now = now or datetime.now(TZ_CN)
    online_map = {row.get("platform"): row for row in online_rows or []}
    stats = usage_stats or {}
    rows = []
    alerts = []

    for name in PLATFORMS:
        data = online_map.get(name) or {}
        if data.get("status") != "ok":
            rows.append({
                "platform": name,
                "status": "unavailable",
                "detail": data.get("detail") or "未查询",
            })
            continue

        packs = packs_for(data, now)
        balance = num(data.get("remaining"))
        if balance is None:
            balance = sum(pack["remaining"] for pack in packs)
        burn, source = burn_rate(stats.get(name))
        forecast = simulate(packs, burn, days, now)

        consumption_runway = round(balance / burn, 1) if burn > 0 else None
        expiries = [pack["expire"] for pack in packs if pack["expire"]]
        expiry_runway = max(days_left(moment, now) for moment in expiries) if expiries else None
        effective_runway = None
        if burn > 0:
            candidates = [value for value in (consumption_runway, expiry_runway)
                          if value is not None]
            effective_runway = min(candidates) if candidates else None

        cycle_packs = cycle_packs_for(data, now)
        cycle_expiring_3 = sum(pack["remaining"] for pack in cycle_packs
                               if within_window(pack, now, 3))
        cycle_expiring_7 = sum(pack["remaining"] for pack in cycle_packs
                               if within_window(pack, now, 7))
        cycle_expiring_15 = sum(pack["remaining"] for pack in cycle_packs
                                if within_window(pack, now, 15))
        cycle_expiring_30 = sum(pack["remaining"] for pack in cycle_packs
                                if within_window(pack, now, 30))
        one_time_expiring_3 = sum(pack["remaining"] for pack in packs
                                  if within_window(pack, now, 3))
        one_time_expiring_7 = sum(pack["remaining"] for pack in packs
                                  if within_window(pack, now, 7))
        one_time_expiring_15 = sum(pack["remaining"] for pack in packs
                                   if within_window(pack, now, 15))
        one_time_expiring_30 = sum(pack["remaining"] for pack in packs
                                   if within_window(pack, now, 30))
        expiring_3 = cycle_expiring_3 + one_time_expiring_3
        expiring_7 = cycle_expiring_7 + one_time_expiring_7
        expiring_15 = cycle_expiring_15 + one_time_expiring_15
        expiring_30 = cycle_expiring_30 + one_time_expiring_30
        # waste_* 仅保留在 JSON 供诊断，页面/状态已改用 expiring_*。
        waste_7 = forecast["waste"].get(7, 0.0)
        waste_15 = forecast["waste"].get(15, 0.0)
        waste_30 = forecast["waste"].get(30, 0.0)
        waste_pct_30 = (waste_30 / balance) if balance > 0 else 0.0
        expiring_pct_7 = (expiring_7 / balance) if balance > 0 else 0.0

        if burn <= 0:
            status = "info"
            note = "无消耗样本，按 0 消耗估算到期上限"
        elif effective_runway is not None and effective_runway < 7:
            status = "warn"
            note = "有效跑道不足 7 天"
        elif expiring_7 >= 100:
            status = "warn"
            note = "7 天内到期占比较高"
        else:
            status = "ok"
            note = ""

        if status == "warn":
            if effective_runway is not None and effective_runway < 7:
                alerts.append("%s：有效跑道仅 %s，需尽快补充或减少使用"
                              % (name, _text_days(effective_runway)))
            else:
                alerts.append("%s：7 天内到期 %s（%.0f%%）"
                              % (name, _text_num(expiring_7), expiring_pct_7 * 100))

        rows.append({
            "platform": name,
            "status": status,
            "balance": round(balance, 2),
            "daily_burn": round(burn, 2),
            "burn_source": source,
            "consumption_runway": consumption_runway,
            "expiry_runway": expiry_runway,
            "effective_runway": effective_runway,
            "expiring_3": round(expiring_3, 2),
            "expiring_7": round(expiring_7, 2),
            "expiring_15": round(expiring_15, 2),
            "expiring_30": round(expiring_30, 2),
            "cycle_expiring_3": round(cycle_expiring_3, 2),
            "cycle_expiring_7": round(cycle_expiring_7, 2),
            "cycle_expiring_15": round(cycle_expiring_15, 2),
            "cycle_expiring_30": round(cycle_expiring_30, 2),
            "one_time_expiring_3": round(one_time_expiring_3, 2),
            "one_time_expiring_7": round(one_time_expiring_7, 2),
            "one_time_expiring_15": round(one_time_expiring_15, 2),
            "one_time_expiring_30": round(one_time_expiring_30, 2),
            "waste_7": round(waste_7, 2),
            "waste_15": round(waste_15, 2),
            "waste_30": round(waste_30, 2),
            "waste_pct_30": round(waste_pct_30, 4),
            "pack_count": len(packs),
            "note": note,
        })

    available = [row for row in rows if row.get("status") != "unavailable"]
    total_balance = round(sum(row.get("balance") or 0 for row in available), 2)
    total_waste_7 = round(sum(row.get("waste_7") or 0 for row in available), 2)
    total_waste_15 = round(sum(row.get("waste_15") or 0 for row in available), 2)
    total_waste_30 = round(sum(row.get("waste_30") or 0 for row in available), 2)
    total_expiring_3 = round(sum(row.get("expiring_3") or 0 for row in available), 2)
    total_expiring_7 = round(sum(row.get("expiring_7") or 0 for row in available), 2)
    total_expiring_15 = round(sum(row.get("expiring_15") or 0 for row in available), 2)
    total_expiring_30 = round(sum(row.get("expiring_30") or 0 for row in available), 2)
    waste_pct_30 = (total_waste_30 / total_balance) if total_balance > 0 else 0.0

    shortest = None
    for row in available:
        runway = row.get("effective_runway")
        if runway is None:
            continue
        if shortest is None or runway < shortest["days"]:
            reason = "消耗"
            if row.get("expiry_runway") is not None and row["expiry_runway"] <= runway:
                reason = "到期"
            shortest = {"platform": row["platform"], "days": runway,
                        "reason": reason}

    return {
        "generated_at": iso(now),
        "days": days,
        "total_balance": total_balance,
        "total_waste_7": total_waste_7,
        "total_waste_15": total_waste_15,
        "total_waste_30": total_waste_30,
        "total_expiring_3": total_expiring_3,
        "total_expiring_7": total_expiring_7,
        "total_expiring_15": total_expiring_15,
        "total_expiring_30": total_expiring_30,
        "waste_pct_30": round(waste_pct_30, 4),
        "shortest": shortest,
        "alerts": alerts,
        "platforms": rows,
    }


def _text_num(value):
    if value is None:
        return "—"
    value = float(value)
    if abs(value - round(value)) < 1e-9:
        return "{:,}".format(int(round(value)))
    return "{:,.2f}".format(value).rstrip("0").rstrip(".")


def _text_days(value):
    if value is None:
        return "—"
    return "%.1f 天" % float(value) if float(value) < 10 else "%.0f 天" % float(value)


def _load_stats(payload):
    import usage_history
    history = usage_history.load()
    return usage_history.summarize(
        payload.get("platforms") or [], history,
        generated_at=payload.get("generated_at"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--online", default=str(DEFAULT_ONLINE))
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    path = Path(args.online)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print("无法读取在线快照：%s" % exc, file=sys.stderr)
        return 1

    stats = _load_stats(payload)
    result = analyze(payload.get("platforms"), stats, days=args.days)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print("平台\t余额\t日均\t消耗跑道\t到期跑道\t有效跑道\t7天到期\t15天到期\t30天到期\t判断")
    for row in result["platforms"]:
        if row.get("status") == "unavailable":
            print("%s\t—\t—\t—\t—\t—\t—\t—\t—\t未查询" % row["platform"])
            continue
        print("%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s" % (
            row["platform"], _text_num(row.get("balance")),
            "无样本" if row.get("burn_source") == "none" else _text_num(row.get("daily_burn")),
            _text_days(row.get("consumption_runway")),
            _text_days(row.get("expiry_runway")),
            _text_days(row.get("effective_runway")),
            _text_num(row.get("expiring_7")),
            _text_num(row.get("expiring_15")),
            _text_num(row.get("expiring_30")),
            row.get("status"),
        ))
    print("")
    print("总余额：%s" % _text_num(result["total_balance"]))
    total_exp30 = result.get("total_expiring_30") or 0
    total_balance = result.get("total_balance") or 0
    exp30_pct = (total_exp30 / total_balance * 100) if total_balance else 0
    print("30 天内到期：%s（%.1f%%）" % (_text_num(total_exp30), exp30_pct))
    shortest = result.get("shortest")
    if shortest:
        print("最短跑道：%s · %s（受%s约束）" % (
            shortest["platform"], _text_days(shortest["days"]), shortest["reason"]))
    else:
        print("最短跑道：无可用消耗样本")
    for alert in result.get("alerts") or []:
        print("注意：%s" % alert)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

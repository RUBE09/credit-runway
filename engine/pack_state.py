#!/usr/bin/env python3
"""Per-pack credit tracking: cumulative consumption that survives pack depletion.

Why this exists
---------------
Platforms report ``used`` per *active* pack. WorkBuddy consumes FEFO: once a pack
is used up it turns into ``Status=3, remain=0`` and drops out of the active list,
so the platform-level sum of ``used`` falls back. ``usage_history`` used to read
that as a cycle reset and discarded the whole interval (today's consumption was
reported 3x too low on heavy days). MiniMax periodically tops packs back up
(``used`` back to 0, ``remaining`` back to full) which the old logic counted as
neither earned nor used.

How it works
------------
Every pack is tracked by a stable id across snapshots (``reports/.pack-state.json``,
atomic replace, same pattern as the task cache). Between two snapshots:

  consumption = sum of positive ``used`` growth per pack
              + ``used`` of packs first seen after a reset
              + ``remaining`` of packs that vanished *before* expiry (used up)
  refill      = ``used`` that was reset while ``remaining`` came back (MiniMax)
  granted     = capacity of packs seen for the first time (+ top-ups)
  waste       = ``remaining`` of packs that vanished *at/after* expiry

The snapshot rows get ``used_cum`` / ``granted_cum`` (monotonic counters) plus a
``delta`` block for diagnostics. ``usage_history`` differences the counters instead
of the raw ``used`` sum. Platforms without stable pack ids (Qoder only exposes
aggregated quota) are skipped and keep the legacy heuristic.

Cold start: ``used_cum`` = sum of ``used`` over active packs, so the counter
continues from the legacy value instead of jumping; nothing is reported as
consumed or granted on that first run.

Read-only towards the platforms: this module never talks to a network.
"""

import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
TZ_CN = timezone(timedelta(hours=8))
STATE_PATH = HERE / "reports" / ".pack-state.json"
VERSION = 1
EPS = 1e-6


def _num(value, default=0.0):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        return default
    return parsed


def _ts(value):
    """Parse 'YYYY-MM-DD HH:MM' (collect_online.iso output) → aware datetime."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ_CN)
    return parsed.astimezone(TZ_CN)


def load(path=None):
    """Return the persisted state; an empty dict means cold start."""
    path = Path(path or STATE_PATH)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict) or state.get("version") != VERSION:
        return {}
    if not isinstance(state.get("platforms"), dict):
        return {}
    return state


def save(state, path=None):
    """Atomic replace; callers treat errors as non-fatal."""
    path = Path(path or STATE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    state["version"] = VERSION
    state["updated_at"] = datetime.now(TZ_CN).isoformat(timespec="seconds")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _diff(prev, packs, now):
    """Diff one platform's pack list against its previous state.

    ``packs`` maps id → {used, remaining, expire_at, active}. Returns the new
    per-platform state plus the interval deltas.
    """
    old_packs = prev.get("packs") if isinstance(prev, dict) else None
    old_packs = old_packs if isinstance(old_packs, dict) else {}
    # 冷启动 = 这个平台从没被追踪过；包列表暂时为空（全部过期）不算冷启动。
    cold = not isinstance(prev, dict) or prev.get("cumulative_used") is None
    consumption = granted = refill = waste = 0.0
    assumed_consumed = 0
    new_packs = {}
    for pid, pack in packs.items():
        used = max(0.0, _num(pack.get("used")))
        remaining = max(0.0, _num(pack.get("remaining")))
        active = bool(pack.get("active", True))
        old = old_packs.get(pid)
        if old is None:
            if cold:
                # 冷启动：只继承有效包的已用，让累计值从旧的 used 口径接着走；
                # 追踪前的发放和消耗都不再统计。
                if active:
                    consumption += used
            else:
                granted += remaining + used
                consumption += used
        else:
            d_used = used - old["used"]
            d_rem = remaining - old["remaining"]
            if d_used >= -EPS:
                consumption += max(0.0, d_used)
                topup = d_rem + max(0.0, d_used)
                if topup > EPS:
                    granted += topup
            else:
                # used 回落：包被重置（MiniMax 补满），余额回来了多少就记多少补满；
                # 重置之后已经用掉的部分 = 当前 used。
                if d_rem > EPS:
                    refill += min(-d_used, d_rem)
                consumption += used
        new_packs[pid] = {
            "used": used,
            "remaining": remaining,
            "expire_at": pack.get("expire_at"),
            "active": active,
        }
    for pid, old in old_packs.items():
        if pid in packs:
            continue
        remaining = old["remaining"]
        if remaining <= EPS:
            continue
        expiry = _ts(old.get("expire_at"))
        if expiry is not None and expiry <= now:
            waste += remaining          # 到期后消失：过期浪费
        else:
            consumption += remaining    # 到期前消失：当作用完
            assumed_consumed += 1

    if cold:
        delta = {"consumption": 0.0, "granted": 0.0, "refill": 0.0, "waste": 0.0,
                 "assumed_consumed": 0, "cold_start": True}
        cumulative_used = consumption
        cumulative_granted = 0.0
    else:
        delta = {
            "consumption": round(consumption, 4),
            "granted": round(granted, 4),
            "refill": round(refill, 4),
            "waste": round(waste, 4),
            "assumed_consumed": assumed_consumed,
            "cold_start": False,
        }
        cumulative_used = _num(prev.get("cumulative_used")) + consumption
        cumulative_granted = _num(prev.get("cumulative_granted")) + granted + refill
    state = {
        "cumulative_used": round(cumulative_used, 4),
        "cumulative_granted": round(cumulative_granted, 4),
        "packs": new_packs,
    }
    return state, delta


def apply(rows, state=None, now=None):
    """Annotate platform rows with cumulative counters; returns per-platform deltas.

    Rows need a ``packs_raw`` list of {id, used, remaining, expire_at, active};
    it is removed from the row afterwards (it never reaches .online.json). Rows
    without ``packs_raw`` (Qoder aggregates, unavailable platforms) are skipped
    and keep their previous state untouched.
    """
    now = now or datetime.now(TZ_CN)
    if state is None:
        state = load()
    state.setdefault("version", VERSION)
    platforms = state.setdefault("platforms", {})
    out = {}
    for row in rows or []:
        raw = row.pop("packs_raw", None)
        name = row.get("platform")
        if not name or raw is None or row.get("status") != "ok":
            continue
        packs = {}
        usable = True
        for pack in raw or []:
            if not isinstance(pack, dict) or not pack.get("id"):
                usable = False
                break
            packs[str(pack["id"])] = pack
        if not usable:
            continue
        state_row, delta = _diff(platforms.get(name), packs, now)
        platforms[name] = state_row
        row["used_cum"] = state_row["cumulative_used"]
        row["granted_cum"] = state_row["cumulative_granted"]
        row["delta"] = delta
        out[name] = delta
    return out


def apply_snapshot(rows, path=None, now=None):
    """load → apply → save. Errors propagate; callers decide whether they are fatal."""
    state = load(path)
    out = apply(rows, state, now)
    save(state, path)
    return out

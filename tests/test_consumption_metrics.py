"""卡片两个口径的回归：包内已用=未过期队列；累计已用=历史差分估算（不展示平台自报值）。"""

import sys
import unittest
from datetime import datetime
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE))

import render_html  # noqa: E402
import usage_history  # noqa: E402

PLATFORM = next(p for p in render_html.PLATFORMS if p["name"] == "WorkBuddy")


def _row(**overrides):
    row = {
        "platform": "WorkBuddy",
        "status": "ok",
        "remaining": 100.0,
        "used": 10.0,
        "total": 110.0,
        "expiring": 0.0,
        "expire_at": "2026-12-31 00:00",
        "source": "test",
        "detail": "",
        "packs": [],
    }
    row.update(overrides)
    return row


def _health(row, totals=None):
    health = {
        "generated_at": "2026-12-01T00:00:00+08:00",
        "overall": "OK",
        "fail_count": 0,
        "warn_count": 0,
        "root": "",
        "tasks": [],
        "tokens": [],
        "logs": [],
        "checks": [],
        "lifecycle": [],
        "_online": [row],
    }
    if totals is not None:
        health["_history_total"] = totals
    return health


def _card(row, totals=None):
    return render_html.card_html(PLATFORM, _health(row, totals))


class CardMetricTests(unittest.TestCase):
    def test_pack_scope_uses_unexpired_cohort_fields(self):
        card = _card(_row(used=999.0, total=1999.0,
                          used_unexpired=55.96, total_unexpired=1156.0))
        self.assertIn("包内已用</span><b>55.96", card)
        self.assertIn("有效包总额</span><b>1,156", card)
        self.assertNotIn("999", card, "平台自报 used 不应出现在卡片上")
        self.assertNotIn("1,999", card, "平台自报 total 不应出现在卡片上")

    def test_pack_scope_null_fields_show_dash(self):
        card = _card(_row(used=108.0, total=1800.0,
                          used_unexpired=None, total_unexpired=None))
        self.assertIn("包内已用</span><b>—", card)
        self.assertIn("有效包总额</span><b>—", card)
        self.assertNotIn("108", card, "无包级队列的平台不应回退展示平台聚合值")
        self.assertNotIn("1,800", card)

    def test_old_snapshot_without_fields_falls_back(self):
        card = _card(_row())
        self.assertIn("包内已用</span><b>10", card)
        self.assertIn("有效包总额</span><b>110", card)

    def test_cumulative_uses_history_total_not_platform(self):
        totals = {"WorkBuddy": {"total": 4695.6, "start": "2026-11-05"}}
        card = _card(_row(used_cum=999.0), totals)
        self.assertIn("累计已用</span><b>4,695.6", card)
        self.assertNotIn("999", card, "pack_state 的 used_cum 不应再出现在卡片上")
        for banned in ("（估算）", "历史差分估算", "自 2026-11-05 起", "无历史快照"):
            self.assertNotIn(banned, card, "卡片不应显示口径注释：%s" % banned)

    def test_meter_uses_unexpired_total_when_present(self):
        card = _card(_row(remaining=100.0, used=50.0, total=110.0,
                          used_unexpired=50.0, total_unexpired=200.0))
        self.assertIn("width:50.0%", card, "仪表条应与未过期总额同口径")

    def test_meter_falls_back_without_cohort(self):
        card = _card(_row(remaining=100.0, total=110.0))
        self.assertIn("width:90.9%", card, "旧快照回退到平台总额")

    def test_cumulative_missing_history_shows_dash(self):
        card = _card(_row())
        self.assertIn("累计已用</span><b>—", card)
        self.assertNotIn("无历史快照", card)
        self.assertNotIn("（估算）", card)


class TotalConsumptionTests(unittest.TestCase):
    @staticmethod
    def _record(moment, **row):
        payload = {"platform": "WorkBuddy", "remaining": 1000.0, "used": 0.0}
        payload.update(row)
        return {"generated_at": moment, "platforms": [payload]}

    def test_tracked_counters_are_summed_exactly(self):
        history = [
            self._record("2026-11-29T10:00:00+08:00", used_cum=100),
            self._record("2026-11-29T11:00:00+08:00", used_cum=160),
            self._record("2026-11-29T12:00:00+08:00", used_cum=200),
        ]
        totals = usage_history.total_consumption(history)
        entry = totals["WorkBuddy"]
        self.assertEqual(entry["total"], 100.0)
        self.assertEqual(entry["intervals"], 2)
        self.assertEqual(entry["estimated_intervals"], 0)
        self.assertEqual(entry["start"], "2026-11-29")

    def test_legacy_intervals_use_used_delta(self):
        history = [
            self._record("2026-11-20T10:00:00+08:00", used=100.0, remaining=1000.0),
            self._record("2026-11-20T11:00:00+08:00", used=150.0, remaining=950.0),
        ]
        totals = usage_history.total_consumption(history)
        self.assertEqual(totals["WorkBuddy"]["total"], 50.0)

    def test_balance_drop_estimates_legacy_reset(self):
        history = [
            self._record("2026-11-20T10:00:00+08:00", used=500.0, remaining=1500.0),
            self._record("2026-11-20T11:00:00+08:00", used=20.0, remaining=1200.0),
        ]
        totals = usage_history.total_consumption(history)
        entry = totals["WorkBuddy"]
        self.assertEqual(entry["total"], 300.0, "包耗尽回落时按余额差估算")
        self.assertEqual(entry["estimated_intervals"], 1)

    def test_untrusted_intervals_are_skipped(self):
        history = [
            self._record("2026-11-20T10:00:00+08:00", used=100.0, remaining=None),
            self._record("2026-11-20T11:00:00+08:00", used=50.0, remaining=None),
        ]
        totals = usage_history.total_consumption(history)
        entry = totals["WorkBuddy"]
        self.assertEqual(entry["total"], 0.0)
        self.assertEqual(entry["intervals"], 0)


class SharedSeriesTests(unittest.TestCase):
    @staticmethod
    def _record(moment, **row):
        payload = {"platform": "WorkBuddy", "remaining": 1000.0, "used": 0.0}
        payload.update(row)
        return {"generated_at": moment, "platforms": [payload]}

    def _history(self):
        return [
            self._record("2026-11-29T10:00:00+08:00", used_cum=100),
            self._record("2026-11-29T10:00:00+08:00", used_cum=110),  # 同刻重复
            self._record("2026-11-29T11:00:00+08:00", used_cum=160),
            self._record("2026-11-29T12:00:00+08:00", used_cum=200),
        ]

    def test_stats_match_when_series_is_shared(self):
        history = self._history()
        series = usage_history.series_of(history)
        self.assertEqual(
            usage_history.summarize([], history, now=_NOW),
            usage_history.summarize([], history, now=_NOW, series=series))
        self.assertEqual(
            usage_history.daily_series([], history, now=_NOW, series=series),
            usage_history.daily_series([], history, now=_NOW))
        self.assertEqual(
            usage_history.window_stats([], history, now=_NOW, days=3, series=series),
            usage_history.window_stats([], history, now=_NOW, days=3))
        self.assertEqual(
            usage_history.period_compare([], history, now=_NOW, windows=(7, 30),
                                         series=series),
            usage_history.period_compare([], history, now=_NOW, windows=(7, 30)))
        self.assertEqual(
            usage_history.total_consumption(history, series=series),
            usage_history.total_consumption(history))

    def test_series_dedupes_same_timestamp_keeping_last(self):
        series = usage_history.series_of(self._history())
        points = series["WorkBuddy"]
        self.assertEqual(len(points), 3)
        self.assertEqual(points[0][3], 110)  # 同刻保留最后一条 used_cum


_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=usage_history.TZ_CN)


if __name__ == "__main__":
    unittest.main()

"""治理层引擎测试（从私有仓 test_monitoring.py 逐字提取，仅剥离私有依赖）。

提取规则：只保留不依赖 collect_online / wrappers / apps / qoder_signin /
minimax_runner / trae_credit_monitor 的测试类；断言逐字不变；StackConfigTests
只保留不依赖私有仓目录布局与 MANIFEST 的方法。
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE))

import credit_value  # noqa: E402
import pack_state  # noqa: E402
import render_html  # noqa: E402
import runway  # noqa: E402
import stack_config  # noqa: E402
import usage_history  # noqa: E402
import weekly  # noqa: E402

NOW = datetime(2026, 11, 9, 12, 0, tzinfo=runway.TZ_CN)

def _pack(remaining, days_left, count_for_expiry=True):
    return {
        "remaining": remaining,
        "days_left": days_left,
        "count_for_expiry": count_for_expiry,
    }


def _online_row(packs, remaining):
    return {
        "platform": "WorkBuddy",
        "status": "ok",
        "remaining": remaining,
        "packs": packs,
    }


class RunwayStatusTests(unittest.TestCase):
    def _workbuddy_row(self, packs, remaining, stats=None):
        result = runway.analyze(
            [_online_row(packs, remaining)],
            {"WorkBuddy": stats or {}},
            now=NOW,
        )
        return next(row for row in result["platforms"]
                    if row["platform"] == "WorkBuddy")

    def test_visible_seven_day_expiry_drives_warning(self):
        packs = [
            _pack(100, 5),
            _pack(500, 20),
            _pack(200, 10, count_for_expiry=False),
        ]
        row = self._workbuddy_row(packs, 800, {"daily": 10})

        self.assertEqual(row["expiring_3"], 0)
        self.assertEqual(row["expiring_7"], 100)
        self.assertEqual(row["expiring_15"], 300)
        self.assertEqual(row["expiring_30"], 800)
        self.assertEqual(row["one_time_expiring_7"], 100)
        self.assertEqual(row["cycle_expiring_7"], 0)
        self.assertEqual(row["effective_runway"], 20)
        self.assertEqual(row["status"], "warn")
        self.assertEqual(row["note"], "7 天内到期占比较高")
        self.assertEqual(render_html.runway_hint(row), "7 天内到期")

    def test_no_burn_is_info_even_if_all_expires_soon(self):
        row = self._workbuddy_row([_pack(1000, 10)], 1000)

        self.assertEqual(row["status"], "info")
        self.assertGreaterEqual(row["waste_pct_30"], 0.9)
        self.assertEqual(render_html.runway_hint(row), "无消耗样本")

    def test_monthly_pack_counts_in_window_but_not_runway(self):
        packs = [
            _pack(100, 20),
            _pack(200, 5, count_for_expiry=False),
        ]
        row = self._workbuddy_row(packs, 300)

        self.assertEqual(row["balance"], 300)
        self.assertEqual(row["expiring_7"], 200)
        self.assertEqual(row["expiring_15"], 200)
        self.assertEqual(row["expiring_30"], 300)
        self.assertEqual(row["cycle_expiring_7"], 200)
        self.assertEqual(row["one_time_expiring_7"], 0)
        self.assertIsNone(row["effective_runway"])
        self.assertEqual(render_html.runway_hint(row), "无消耗样本")

    def test_monthly_pack_extends_consumption_runway_but_not_expiry_runway(self):
        """3A 口径：周期额度计入余额/消耗跑道，但不作为到期上限。"""
        packs = [_pack(200, 5, count_for_expiry=False)]
        row = self._workbuddy_row(packs, 300, {"daily": 10})

        self.assertEqual(row["balance"], 300)
        self.assertEqual(row["consumption_runway"], 30)
        self.assertIsNone(row["expiry_runway"])
        self.assertEqual(row["effective_runway"], 30)
        self.assertEqual(row["expiring_7"], 200)

    def test_three_day_window_only_counts_imminent_packs(self):
        packs = [
            _pack(50, 2),
            _pack(100, 5),
            _pack(500, 20),
        ]
        row = self._workbuddy_row(packs, 650, {"daily": 10})

        self.assertEqual(row["expiring_3"], 50)
        self.assertEqual(row["expiring_7"], 150)
        self.assertEqual(row["expiring_30"], 650)
        self.assertEqual(row["one_time_expiring_3"], 50)
        self.assertEqual(row["cycle_expiring_3"], 0)

    def test_window_uses_day_count_not_exact_instant(self):
        """A pack labelled "3 天" must land in the 3-day column even when the
        exact expiry instant is a few hours past three days."""
        pack = {
            "remaining": 100,
            "days_left": 3.0,
            "count_for_expiry": True,
            "expire_at": (NOW + timedelta(days=3, hours=1)).strftime("%Y-%m-%d %H:%M:%S"),
        }
        row = self._workbuddy_row([pack], 100, {"daily": 10})

        self.assertEqual(row["expiring_3"], 100)

    def test_three_day_window_agrees_with_card_label(self):
        packs = [_pack(400, 3), _pack(100, 5)]
        row = self._workbuddy_row(packs, 500, {"daily": 10})
        nearest = render_html.nearest_expiry([
            {"remaining": 400, "days_left": 3, "count_for_expiry": True},
        ])

        self.assertEqual(nearest["days"], 3)
        self.assertEqual(row["expiring_3"], nearest["remaining"])

    def test_effective_runway_is_the_shorter_constraint(self):
        row = self._workbuddy_row([_pack(1000, 20)], 1000, {"daily": 100})

        self.assertEqual(row["consumption_runway"], 10)
        self.assertEqual(row["expiry_runway"], 20)
        self.assertEqual(row["effective_runway"], 10)
        self.assertEqual(row["status"], "ok")


class NearestExpiryTests(unittest.TestCase):
    def _packs(self):
        return [
            {"remaining": 856.88, "days_left": 5.9,
             "expire_at": "2026-11-29 15:52", "count_for_expiry": True},
            {"remaining": 100, "days_left": 5.9,
             "expire_at": "2026-11-29 16:07", "count_for_expiry": True},
            {"remaining": 100, "days_left": 6.2,
             "expire_at": "2026-11-30 00:05", "count_for_expiry": True},
            {"remaining": 500, "days_left": 6.4,
             "expire_at": "2026-11-30 23:59", "count_for_expiry": False},
            {"remaining": 0, "days_left": 5.1,
             "expire_at": "2026-11-28 00:00", "count_for_expiry": True},
        ]

    def test_nearest_day_sums_same_day_and_excludes_monthly(self):
        nearest = render_html.nearest_expiry(self._packs())

        self.assertEqual(nearest["days"], 6)
        self.assertEqual(nearest["remaining"], 956.88)

    def test_nearest_cycle_quota_is_included(self):
        cycle = render_html.nearest_cycle(self._packs())

        self.assertEqual(cycle["remaining"], 500)
        self.assertEqual(cycle["expire_at"], "2026-11-30 23:59")

    def test_workbuddy_card_uses_nearest_expiry_day(self):
        health = {
            "tasks": [{"Task": "WorkBuddyAutoSignin", "State": "Ready",
                       "NextRun": "11-24 00:05", "Status": "OK"}],
            "tokens": [{"Platform": "WorkBuddy", "Status": "OK",
                        "Days": "-", "Detail": "本地凭据可读"}],
            "logs": [{"Platform": "WorkBuddy", "Status": "OK",
                      "LastResult": "ALREADY", "LastWrite": "11-23 12:45",
                      "Detail": ""}],
            "_online": [{
                "platform": "WorkBuddy", "status": "ok",
                "remaining": 4748.88, "used": 643.12, "total": 5392,
                "expire_at": "2026-11-29 15:52", "packs": self._packs(),
            }],
        }

        html = render_html.card_html(render_html.PLATFORMS[0], health)

        self.assertIn("还有 6 天", html)
        self.assertIn("过期 956.88 积分", html)
        self.assertIn("周期额度 500", html)
        self.assertIn("11-30 重置", html)
        self.assertIn("card-expiry-note", html)
        self.assertNotIn("7 天内到期", html)

    def test_card_uses_exact_runway_window_and_has_no_inline_chip(self):
        health = {
            "tasks": [{"Task": "TraeAutoSignin", "State": "Ready",
                       "NextRun": "11-25 00:23", "Status": "OK"}],
            "tokens": [{"Platform": "Trae CN", "Status": "OK",
                        "Days": "13", "Detail": "登录凭证有效"}],
            "logs": [{"Platform": "Trae CN", "Status": "OK",
                      "LastResult": "exit=0; refresh=no",
                      "LastWrite": "11-24 18:32", "Detail": ""}],
            "_online": [{
                "platform": "Trae CN", "status": "ok",
                "remaining": 4588.08, "used": 1511.92, "total": 6100,
                "packs": [{"remaining": 988.08, "days_left": 7.0,
                           "expire_at": "2026-12-01 21:47",
                           "count_for_expiry": True}],
            }],
            "_runway": {"platforms": [{
                "platform": "Trae CN", "status": "warn",
                "expiring_7": 0, "one_time_expiring_7": 0,
            }]},
        }

        html = render_html.card_html(render_html.PLATFORMS[4], health)

        self.assertIn("expiry-slot", html)
        self.assertNotIn("7 天内到期", html)
        self.assertNotIn("1,588", html)


class TodayUsageTests(unittest.TestCase):
    def test_block_lists_earned_used_and_net(self):
        health = {
            "generated_at": "2026-11-25T22:35:01+08:00",
            "_usage_stats": {
                "WorkBuddy": {"today": 50.0, "today_earned": 110.0,
                              "today_net": 60.0},
                "Qoder Intl": {"today": 15.0, "today_earned": 0.0,
                               "today_net": -15.0},
                "MiniMax Code": {"today": None},
            },
        }

        html = render_html.today_usage_block(health)

        self.assertIn("今日积分变化", html)
        self.assertIn("+110", html)
        self.assertIn("-15", html)
        self.assertIn("today-pos", html)
        self.assertIn("today-neg", html)
        self.assertIn("22:35 采样", html)
        self.assertEqual(html.count('class="today-row'), 7)
        self.assertEqual(html.count('class="today-empty">—'), 9)

    def test_block_without_today_samples(self):
        html = render_html.today_usage_block({
            "_usage_stats": {"WorkBuddy": {"today": None}},
        })

        self.assertIn("今日尚无实测样本", html)
        self.assertNotIn("today-table", html)


class TodayUsageHistoryTests(unittest.TestCase):
    @staticmethod
    def _entry(moment, used, remaining):
        return {
            "generated_at": moment,
            "platforms": [{"platform": "WorkBuddy", "used": used,
                           "remaining": remaining}],
        }

    def test_earned_is_remaining_plus_used_delta(self):
        history = [
            self._entry("2026-11-24T23:00:00+08:00", 100, 400),
            self._entry("2026-11-25T10:00:00+08:00", 120, 480),
            self._entry("2026-11-25T20:00:00+08:00", 150, 450),
        ]
        now = datetime(2026, 11, 25, 22, 0, tzinfo=usage_history.TZ_CN)

        row = usage_history.summarize([], history=history, now=now)["WorkBuddy"]

        self.assertEqual(row["today"], 50)
        self.assertEqual(row["today_earned"], 100)
        self.assertEqual(row["today_net"], 50)

    def test_counter_reset_is_not_counted_as_earned(self):
        history = [
            self._entry("2026-11-25T10:00:00+08:00", 100, 400),
            self._entry("2026-11-25T15:00:00+08:00", 150, 350),
            self._entry("2026-11-25T20:00:00+08:00", 110, 390),
        ]
        now = datetime(2026, 11, 25, 22, 0, tzinfo=usage_history.TZ_CN)

        row = usage_history.summarize([], history=history, now=now)["WorkBuddy"]

        self.assertEqual(row["today"], 50)
        self.assertEqual(row["today_earned"], 0)
        self.assertEqual(row["today_net"], -50)


class RecentUsageTests(unittest.TestCase):
    @staticmethod
    def _entry(moment, used, remaining):
        return {
            "generated_at": moment,
            "platforms": [{"platform": "WorkBuddy", "used": used,
                           "remaining": remaining}],
        }

    def test_window_stats_sums_three_calendar_days(self):
        history = [
            self._entry("2026-11-23T23:00:00+08:00", 100, 400),
            self._entry("2026-11-24T10:00:00+08:00", 120, 480),
            self._entry("2026-11-25T10:00:00+08:00", 150, 450),
            self._entry("2026-11-26T10:00:00+08:00", 160, 460),
        ]
        now = datetime(2026, 11, 26, 12, 0, tzinfo=usage_history.TZ_CN)

        row = usage_history.window_stats([], history=history, now=now)[
            "WorkBuddy"]

        self.assertEqual(row["earned"], 120)
        self.assertEqual(row["used"], 60)
        self.assertEqual(row["net"], 60)
        self.assertEqual(row["measured_days"], 3)
        self.assertEqual([d["day"] for d in row["days"]],
                         ["2026-11-24", "2026-11-25", "2026-11-26"])

    def test_block_shows_coverage_and_totals(self):
        health = {
            "generated_at": "2026-11-26T12:00:00+08:00",
            "_window_stats": {
                "WorkBuddy": {"earned": 120, "used": 60, "net": 60,
                              "measured_days": 3, "days": []},
                "Qoder CN": {"earned": 100, "used": 40, "net": 60,
                             "measured_days": 2, "days": []},
            },
        }

        html = render_html.recent_usage_block(health)

        self.assertIn("近三日积分变化", html)
        self.assertIn("3/3 天", html)
        self.assertIn("2/3 天", html)
        self.assertIn("+120", html)
        self.assertIn("+60", html)


class LogResultTextTests(unittest.TestCase):
    def test_raw_codes_map_to_plain_wording(self):
        self.assertEqual(render_html.log_result_text("ALREADY"), "今日已签")
        self.assertEqual(render_html.log_result_text("CLAIMED"), "已领取")
        self.assertEqual(render_html.log_result_text("exit=0; refresh=no"), "已执行")
        self.assertEqual(render_html.log_result_text("exit=0; refresh=yes"), "已执行并刷新")
        self.assertEqual(render_html.log_result_text("UNKNOWN"), "UNKNOWN")
        self.assertEqual(render_html.log_result_text(""), "")


class RunwayHintTests(unittest.TestCase):
    def test_hint_labels_are_at_most_two_characters(self):
        cases = [
            ({"status": "ok", "burn_source": "7d", "effective_runway": 20}, "正常"),
            ({"status": "unavailable"}, "未查"),
            ({"status": "info", "burn_source": "none"}, "缺样"),
            ({"status": "warn", "burn_source": "7d", "effective_runway": 3}, "不足"),
            ({"status": "warn", "burn_source": "7d", "effective_runway": 20}, "到期"),
        ]
        for row, expected in cases:
            label = render_html.runway_hint_short(row)
            self.assertEqual(label, expected)
            self.assertLessEqual(len(label), 2, label)


class RunwayTableTests(unittest.TestCase):
    def _health(self):
        row = {
            "platform": "WorkBuddy", "status": "ok",
            "effective_runway": 12, "expiry_runway": 20,
            "consumption_runway": 20, "daily_burn": 10,
            "burn_source": "7d", "balance": 1000,
            "expiring_3": 30, "expiring_7": 100,
            "expiring_15": 200, "expiring_30": 500,
            "note": "",
        }
        return {"_runway": {
            "platforms": [row],
            "total_balance": 1000,
            "total_expiring_3": 30, "total_expiring_7": 100,
            "total_expiring_15": 200, "total_expiring_30": 500,
            "shortest": {},
        }}

    def test_three_day_column_is_rendered(self):
        html = render_html.runway_section(self._health())

        self.assertIn("3天到期", html)
        self.assertIn('class="num e3"', html)
        self.assertIn("3/7/15/30", html)
        # <thead> 也会匹配 "<th"，只数真正的表头单元格
        self.assertEqual(html.count("<th class=") + html.count("<th>"), 9)

    def test_hint_cells_render_short_labels(self):
        html = render_html.runway_section(self._health())
        cells = html.split('class="runway-hint')[1:]
        labels = [cell.split(">")[1].split("<")[0].strip() for cell in cells]

        self.assertTrue(labels)
        for label in labels:
            self.assertLessEqual(len(label), 2, label)

    def test_zero_expiry_cells_are_muted(self):
        health = self._health()
        row = health["_runway"]["platforms"][0]
        for key in ("expiring_3", "expiring_7", "expiring_15", "expiring_30"):
            row[key] = 0
        for key in ("total_expiring_3", "total_expiring_7",
                    "total_expiring_15", "total_expiring_30"):
            health["_runway"][key] = 0
        html = render_html.runway_section(health)

        self.assertIn('class="num e3 is-zero"', html)
        self.assertIn('class="num e30 is-zero"', html)

    def test_nonzero_expiry_cells_keep_their_color(self):
        html = render_html.runway_section(self._health())

        self.assertIn('class="num e3"', html)
        self.assertNotIn('class="num e3 is-zero"', html)

    def test_unavailable_row_keeps_column_count(self):
        health = self._health()
        health["_runway"]["platforms"][0]["status"] = "unavailable"
        html = render_html.runway_section(health)

        self.assertIn("3天到期", html)
        self.assertIn("未查", html)


class TrendSectionTests(unittest.TestCase):
    def test_empty_trend_still_renders_change_blocks(self):
        html = render_html.trend_section({
            "_usage_daily": {},
            "_usage_stats": {},
            "_window_stats": {},
        })

        self.assertIn("今日积分变化", html)
        self.assertIn("近三日积分变化", html)
        self.assertIn("尚无趋势样本", html)


class ExpiryLabelTests(unittest.TestCase):
    def test_addon_upper_bound_is_labelled(self):
        label = render_html.expiry_label({
            "packs": [{"kind": "30 天上限", "days_left": 30, "expire_at": None}],
        })
        self.assertEqual(label, "≤30 天")

    def test_exact_expiry_date_wins(self):
        label = render_html.expiry_label({"expire_at": "2026-11-29 15:52"})
        self.assertEqual(label, "11-29 15:52")


class PackStateTests(unittest.TestCase):
    """按包增量累计：积分包耗尽 / 过期 / 补满都不再让消耗统计失真。"""

    NOW = datetime(2026, 11, 30, 12, 0, tzinfo=pack_state.TZ_CN)

    def _pack(self, pid, used, remaining, expire_days=10, active=True):
        return {"id": pid, "used": used, "remaining": remaining,
                "expire_at": (self.NOW + timedelta(days=expire_days)).strftime("%Y-%m-%d %H:%M"),
                "active": active}

    def _run(self, state, raw, now=None):
        row = {"platform": "WorkBuddy", "status": "ok", "used": 0, "remaining": 0,
               "packs_raw": raw}
        deltas = pack_state.apply([row], state, now or self.NOW)
        self.assertNotIn("packs_raw", row)
        return row, deltas["WorkBuddy"]

    def test_cold_start_inherits_active_used_and_reports_nothing(self):
        state = {}
        row, delta = self._run(state, [self._pack("a", 40, 60), self._pack("b", 100, 0, active=False)])
        self.assertEqual(row["used_cum"], 40)
        self.assertEqual(row["granted_cum"], 0)
        self.assertTrue(delta["cold_start"])
        self.assertEqual((delta["consumption"], delta["granted"]), (0, 0))

    def test_depleted_pack_keeps_its_consumption(self):
        state = {}
        row, _ = self._run(state, [self._pack("a", 0, 100)])
        self.assertEqual(row["used_cum"], 0)
        row, delta = self._run(state, [self._pack("a", 50, 50)], self.NOW + timedelta(hours=1))
        self.assertEqual((row["used_cum"], delta["consumption"]), (50, 50))
        # a 用完（Status=3）并出现新包 b：旧的 used 口径在这一步会回落到 0
        row, delta = self._run(state, [self._pack("a", 100, 0, active=False), self._pack("b", 0, 100)],
                               self.NOW + timedelta(hours=2))
        self.assertEqual(row["used_cum"], 100)
        self.assertEqual((delta["consumption"], delta["granted"]), (50, 100))
        # a 从列表消失、b 开始消耗
        row, delta = self._run(state, [self._pack("b", 30, 70)], self.NOW + timedelta(hours=3))
        self.assertEqual(row["used_cum"], 130)
        self.assertEqual((delta["consumption"], delta["waste"]), (30, 0))
        self.assertEqual(set(state["platforms"]["WorkBuddy"]["packs"]), {"b"})

    def test_vanish_before_expiry_is_consumption_and_after_expiry_is_waste(self):
        state = {}
        self._run(state, [self._pack("x", 0, 100, expire_days=1), self._pack("y", 0, 100, expire_days=20)])
        # x 到期前消失：当作用完
        _, delta = self._run(state, [self._pack("y", 0, 100, expire_days=19)], self.NOW + timedelta(hours=1))
        self.assertEqual((delta["consumption"], delta["waste"], delta["assumed_consumed"]), (100, 0, 1))
        # y 到期后消失：过期浪费，不算消耗
        _, delta = self._run(state, [], self.NOW + timedelta(days=21))
        self.assertEqual((delta["consumption"], delta["waste"]), (0, 100))
        # 包列表清空后再出现：不是冷启动，新包按发放计，累计不清零
        row, delta = self._run(state, [self._pack("z", 0, 100)], self.NOW + timedelta(days=22))
        self.assertFalse(delta["cold_start"])
        self.assertEqual((delta["granted"], row["used_cum"]), (100, 100))

    def test_refill_counts_as_granted_not_consumption(self):
        state = {}
        self._run(state, [self._pack("m", 400, 600)])
        # MiniMax 补满：used 回到 0，remaining 回到 1000
        row, delta = self._run(state, [self._pack("m", 0, 1000)], self.NOW + timedelta(hours=5))
        self.assertEqual((delta["refill"], delta["consumption"]), (400, 0))
        self.assertEqual((row["granted_cum"], row["used_cum"]), (400, 400))
        # 补满后又用掉 50
        row, delta = self._run(state, [self._pack("m", 50, 950)], self.NOW + timedelta(hours=6))
        self.assertEqual((row["used_cum"], delta["consumption"]), (450, 50))

    def test_topup_is_granted(self):
        state = {}
        self._run(state, [self._pack("t", 20, 80)])
        _, delta = self._run(state, [self._pack("t", 40, 160)], self.NOW + timedelta(hours=1))
        self.assertEqual((delta["consumption"], delta["granted"]), (20, 100))

    def test_rows_without_ids_are_skipped_and_state_untouched(self):
        state = {"platforms": {"WorkBuddy": {"cumulative_used": 5, "cumulative_granted": 0, "packs": {}}}}
        before = json.dumps(state["platforms"], sort_keys=True)
        rows = [{"platform": "Qoder CN", "status": "ok", "used": 3, "remaining": 9, "packs": []},
                {"platform": "WorkBuddy", "status": "unavailable", "detail": "x"},
                {"platform": "Trae CN", "status": "ok", "used": 1, "remaining": 1,
                 "packs_raw": [{"used": 1, "remaining": 1}]}]
        self.assertEqual(pack_state.apply(rows, state, self.NOW), {})
        self.assertEqual(json.dumps(state["platforms"], sort_keys=True), before)
        for row in rows:
            self.assertNotIn("used_cum", row)
            self.assertNotIn("packs_raw", row)

    def test_unavailable_platform_keeps_previous_state(self):
        state = {}
        self._run(state, [self._pack("a", 10, 90)])
        out = pack_state.apply([{"platform": "WorkBuddy", "status": "unavailable", "detail": "timeout"}],
                               state, self.NOW + timedelta(days=5))
        self.assertEqual(out, {})
        self.assertIn("a", state["platforms"]["WorkBuddy"]["packs"])

    def test_save_load_roundtrip_and_broken_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state = {}
            self._run(state, [self._pack("a", 10, 90)])
            pack_state.save(state, path)
            self.assertEqual(pack_state.load(path)["platforms"]["WorkBuddy"]["cumulative_used"], 10)
            self.assertFalse(Path(str(path) + ".tmp").exists())
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(pack_state.load(path), {})
            pack_state.save(state, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            data["version"] = 99
            path.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(pack_state.load(path), {})
            out = pack_state.apply_snapshot(
                [{"platform": "WorkBuddy", "status": "ok", "packs_raw": [self._pack("b", 0, 5)]}], path)
            self.assertTrue(out["WorkBuddy"]["cold_start"])


class CumulativeHistoryTests(unittest.TestCase):
    """used_cum / granted_cum 差分：包耗尽和补满都不再丢区间（F-1 / F-2 的回归）。"""

    NOW = datetime(2026, 11, 29, 13, 0, tzinfo=usage_history.TZ_CN)

    @staticmethod
    def _entry(moment, used, remaining, used_cum=None, granted_cum=None, platform="WorkBuddy"):
        row = {"platform": platform, "used": used, "remaining": remaining}
        if used_cum is not None:
            row["used_cum"] = used_cum
        if granted_cum is not None:
            row["granted_cum"] = granted_cum
        return {"generated_at": moment, "platforms": [row]}

    def test_consumption_survives_pack_depletion(self):
        # 旧口径 used 0→50→0（包 a 用完消失、b 接着用），真实消耗 100
        history = [
            self._entry("2026-11-29T10:00:00+08:00", 0, 200, used_cum=0),
            self._entry("2026-11-29T11:00:00+08:00", 50, 150, used_cum=50),
            self._entry("2026-11-29T12:00:00+08:00", 0, 50, used_cum=100),
        ]
        row = usage_history.summarize([], history=history, now=self.NOW)["WorkBuddy"]
        self.assertAlmostEqual(row["seven_day"], 100.0)
        self.assertAlmostEqual(row["today"], 100.0)
        self.assertAlmostEqual(row["last_delta"], 50.0)
        self.assertFalse(row["last_reset"])
        window = usage_history.window_stats([], history=history, now=self.NOW)["WorkBuddy"]
        self.assertAlmostEqual(window["used"], 100.0)
        daily = usage_history.daily_series([], history=history, now=self.NOW)
        index = daily["days"].index("2026-11-29")
        self.assertAlmostEqual(daily["by_platform"]["WorkBuddy"][index], 100.0)
        self.assertAlmostEqual(daily["totals"][index], 100.0)

    def test_refill_is_counted_as_earned(self):
        # MiniMax 补满：used −400、remaining +400，余额真的回来了
        history = [
            self._entry("2026-11-29T10:00:00+08:00", 400, 1000, used_cum=400, granted_cum=0,
                        platform="MiniMax Code"),
            self._entry("2026-11-29T11:00:00+08:00", 0, 1400, used_cum=400, granted_cum=400,
                        platform="MiniMax Code"),
        ]
        row = usage_history.summarize([], history=history, now=self.NOW)["MiniMax Code"]
        self.assertAlmostEqual(row["today_earned"], 400.0)
        self.assertAlmostEqual(row["today"], 0.0)
        self.assertAlmostEqual(row["today_net"], 400.0)
        window = usage_history.window_stats([], history=history, now=self.NOW)["MiniMax Code"]
        self.assertEqual((round(window["earned"], 4), round(window["used"], 4)), (400.0, 0.0))

    def test_grant_inside_a_legacy_drop_interval_still_counts(self):
        # 旧口径 used 回落 40 的同一段里发了新包：earned 看 granted_cum，不被丢
        history = [
            self._entry("2026-11-29T10:00:00+08:00", 60, 100, used_cum=60, granted_cum=0),
            self._entry("2026-11-29T11:00:00+08:00", 20, 180, used_cum=100, granted_cum=100),
        ]
        row = usage_history.summarize([], history=history, now=self.NOW)["WorkBuddy"]
        self.assertEqual((round(row["today"], 4), round(row["today_earned"], 4)), (40.0, 100.0))
        window = usage_history.window_stats([], history=history, now=self.NOW)["WorkBuddy"]
        self.assertEqual((round(window["used"], 4), round(window["earned"], 4)), (40.0, 100.0))

    def test_legacy_records_estimate_dropped_intervals_from_balance(self):
        """旧记录（无 *_cum）：used 回落且余额下降 → 按余额差估算，而不是整段丢弃。"""
        history = [
            self._entry("2026-11-29T10:00:00+08:00", 0, 200),
            self._entry("2026-11-29T11:00:00+08:00", 50, 150),
            self._entry("2026-11-29T12:00:00+08:00", 0, 50),
        ]
        row = usage_history.summarize([], history=history, now=self.NOW)["WorkBuddy"]
        self.assertAlmostEqual(row["seven_day"], 150.0)
        self.assertFalse(row["last_reset"])
        self.assertEqual(row["today_estimated"], 1)
        self.assertAlmostEqual(row["today_balance_delta"], -150.0)

    def test_legacy_depletion_mid_interval_uses_balance(self):
        """旧口径里包在区间内被用完：Δused 只记到 56，余额却掉了 256 → 以余额差为准。"""
        history = [
            self._entry("2026-11-29T10:00:00+08:00", 0, 4438.0),
            self._entry("2026-11-29T11:00:00+08:00", 56.16, 4181.84),
        ]
        row = usage_history.summarize([], history=history, now=self.NOW)["WorkBuddy"]
        self.assertAlmostEqual(row["today"], 256.16)
        self.assertEqual(row["today_estimated"], 1)
        self.assertEqual(row["today_earned"], 0.0)

    def test_legacy_drop_with_rising_balance_stays_unmeasured(self):
        """used 回落但余额上升（补满/同期发放掩盖了消耗）：消耗未知，仍不计入。"""
        history = [
            self._entry("2026-11-29T10:00:00+08:00", 400, 1000),
            self._entry("2026-11-29T11:00:00+08:00", 0, 1400),
        ]
        row = usage_history.summarize([], history=history, now=self.NOW)["WorkBuddy"]
        self.assertIsNone(row["today"])
        self.assertTrue(row["last_reset"])
        self.assertAlmostEqual(row["today_balance_delta"], 400.0)

    def test_mixed_records_fall_back_on_the_transition_only(self):
        history = [
            self._entry("2026-11-29T10:00:00+08:00", 0, 200),
            self._entry("2026-11-29T11:00:00+08:00", 50, 150, used_cum=50),
            self._entry("2026-11-29T12:00:00+08:00", 0, 50, used_cum=100),
        ]
        row = usage_history.summarize([], history=history, now=self.NOW)["WorkBuddy"]
        self.assertAlmostEqual(row["seven_day"], 100.0)
        self.assertEqual(row["today_estimated"], 0)

    def test_cum_going_backwards_falls_back_to_legacy(self):
        history = [
            self._entry("2026-11-29T10:00:00+08:00", 50, 150, used_cum=500),
            self._entry("2026-11-29T11:00:00+08:00", 60, 140, used_cum=510),
            self._entry("2026-11-29T12:00:00+08:00", 0, 50, used_cum=20),
        ]
        row = usage_history.summarize([], history=history, now=self.NOW)["WorkBuddy"]
        # 第一段按累计计数器（10），第二段累计值回落 → 旧口径：used −60、余额 −90 → 按余额差估 90
        self.assertAlmostEqual(row["seven_day"], 100.0)
        self.assertEqual(row["today_estimated"], 1)

    def test_window_stats_carry_balance_delta_and_estimate_count(self):
        history = [
            self._entry("2026-11-28T10:00:00+08:00", 0, 300),
            self._entry("2026-11-28T12:00:00+08:00", 100, 200),
            self._entry("2026-11-28T23:00:00+08:00", 0, 100),   # used 回落、余额下降 → 估算
        ]
        now = datetime(2026, 11, 28, 23, 30, tzinfo=usage_history.TZ_CN)
        row = usage_history.window_stats([], history=history, now=now)["WorkBuddy"]
        self.assertAlmostEqual(row["used"], 200.0)
        self.assertEqual(row["estimated"], 1)
        self.assertAlmostEqual(row["balance_delta"], -200.0)

    def test_change_block_reconciles_against_balance(self):
        stats = {"WorkBuddy": {"today": 100.0, "today_earned": 0.0, "today_net": -100.0,
                               "today_estimated": 2, "today_balance_delta": -400.0}}
        html = render_html.today_usage_block({"_usage_stats": stats})
        self.assertIn("余额实际变化 -400", html)
        self.assertIn("与净变化相差 300", html)
        self.assertIn("2 段按余额差估算", html)
        self.assertIn('title="余额实际变化 -400', html)

    def test_change_block_is_quiet_when_reconciled(self):
        stats = {"WorkBuddy": {"today": 100.0, "today_earned": 0.0, "today_net": -100.0,
                               "today_estimated": 0, "today_balance_delta": -100.0}}
        html = render_html.today_usage_block({"_usage_stats": stats})
        self.assertNotIn("余额实际变化", html)
        self.assertNotIn('title="余额实际变化', html)

    def test_current_row_counters_flow_into_the_series(self):
        history = [self._entry("2026-11-29T10:00:00+08:00", 0, 200, used_cum=0, granted_cum=0)]
        current = [{"platform": "WorkBuddy", "status": "ok", "used": 0, "remaining": 50,
                    "used_cum": 150, "granted_cum": 100}]
        row = usage_history.summarize(current, history=history,
                                      generated_at="2026-11-29T12:00:00+08:00", now=self.NOW)["WorkBuddy"]
        self.assertEqual((round(row["today"], 4), round(row["today_earned"], 4)), (150.0, 100.0))


class RateFreshnessTests(unittest.TestCase):
    """F-8：credit_rates.json 超过 35 天未更新时，量化区块和 CLI 都要提醒。"""

    NOW = datetime(2026, 11, 30, 12, 0)

    def _rates(self, updated):
        return {"meta": {"updated": updated, "value_band_pct": 5},
                "platforms": {"WorkBuddy": {"unit_low_cny": 0.01}}}

    def test_rate_age_days(self):
        self.assertEqual(credit_value.rate_age_days("2026-11-30", now=self.NOW), 0)
        self.assertEqual(credit_value.rate_age_days("2026-10-26", now=self.NOW), 35)
        self.assertEqual(credit_value.rate_age_days("2026-11-02", now=self.NOW), 28)
        self.assertIsNone(credit_value.rate_age_days("", now=self.NOW))
        self.assertIsNone(credit_value.rate_age_days("not a date", now=self.NOW))
        self.assertIsNone(credit_value.rate_age_days(None, now=self.NOW))

    def test_warning_only_after_threshold(self):
        self.assertEqual(credit_value.stale_warning("2026-11-30", now=self.NOW), "")
        self.assertEqual(credit_value.stale_warning("2026-10-26", now=self.NOW), "")
        self.assertIn("36 天未更新", credit_value.stale_warning("2026-10-25", now=self.NOW))
        self.assertIn("2026-10-25", credit_value.stale_warning("2026-10-25", now=self.NOW))
        self.assertIn("updated", credit_value.stale_warning("", now=self.NOW))

    def test_section_renders_stale_notice(self):
        real_warning = credit_value.stale_warning
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rates.json"
            online = [{"platform": "WorkBuddy", "status": "ok", "remaining": 100}]
            # build_section 不接收 now，用固定"今天"替换判定函数
            fixed = lambda updated, now=None: real_warning(updated, now=self.NOW)
            with mock.patch.object(credit_value, "stale_warning", side_effect=fixed):
                path.write_text(json.dumps(self._rates("2026-09-01")), encoding="utf-8")
                html = credit_value.build_section(online, path)
                self.assertIn("quant-note is-stale", html)
                self.assertIn("费率已 90 天未更新", html)
                self.assertIn("2026-09-01", html)

                path.write_text(json.dumps(self._rates("2026-11-30")), encoding="utf-8")
                html = credit_value.build_section(online, path)
                self.assertNotIn("is-stale", html)

    def test_text_output_and_real_rates_file(self):
        result = credit_value.compute(
            [{"platform": "WorkBuddy", "status": "ok", "remaining": 100}],
            self._rates("2026-09-01"))
        with mock.patch.object(credit_value, "stale_warning", return_value="⚠ 费率已 90 天未更新"):
            text = credit_value.render_text(result)
        self.assertIn("⚠ 费率已 90 天未更新", text)
        # 真实费率表：日期合法、在有效期内（MANIFEST 要求每月更新）
        rates = credit_value.load_rates()
        age = credit_value.rate_age_days(rates["meta"]["updated"])
        self.assertIsNotNone(age)
        self.assertLessEqual(age, credit_value.RATE_STALE_DAYS,
                             "credit_rates.json 已 %s 天未更新，请按 MANIFEST 核对价格" % age)
        self.assertEqual(rates["meta"].get("usd_cny"), 6.66)


class ExpiryDetailTests(unittest.TestCase):
    """到期明细区块：按平台、按到期日汇总；未知日期与更晚的单独列出。"""

    def _health(self):
        return {"_online": [
            {"platform": "WorkBuddy", "status": "ok", "packs": [
                {"remaining": 100, "days_left": 1.2, "expire_at": "2026-12-01 00:05", "kind": "一次性包", "count_for_expiry": True},
                {"remaining": 8, "days_left": 1.3, "expire_at": "2026-12-01 01:51", "kind": "一次性包", "count_for_expiry": True},
                {"remaining": 500, "days_left": 1.0, "expire_at": "2026-11-30 23:59", "kind": "月度包", "count_for_expiry": False},
                {"remaining": 100, "days_left": 2.0, "expire_at": "2026-12-02 00:05", "kind": "一次性包", "count_for_expiry": True},
                {"remaining": 100, "days_left": 40.0, "expire_at": "2027-01-09 00:05", "kind": "一次性包", "count_for_expiry": True},
            ]},
            {"platform": "Qoder CN", "status": "ok", "packs": [
                {"remaining": 92, "days_left": 2.5, "expire_at": "2026-12-02 13:56", "kind": "签到加购 · 领取后 30 天", "count_for_expiry": True},
                {"remaining": 100, "days_left": 30.0, "expire_at": None, "kind": "加购（日期未知，30 天上限）", "count_for_expiry": True},
            ]},
            {"platform": "Trae CN", "status": "unavailable", "detail": "x"},
        ]}

    def test_cards_group_by_day_and_mark_unknown_and_later(self):
        html = render_html.expiry_detail_section(self._health())
        self.assertIn("expiry-cards", html)
        self.assertEqual(html.count('<article class="exp-card"'), 2)   # Trae 未查询 -> 跳过
        self.assertIn('viewBox="0 0 344 92"', html)                    # 35 天到期柱
        self.assertIn("12-01", html)
        self.assertIn("108", html)                    # 100 + 8 same day
        self.assertIn("日期未知", html)
        self.assertIn("更晚", html)
        self.assertNotIn("Trae CN", html)           # unavailable platforms are skipped
        self.assertIn("--tone:#f43f5e", html)       # 1-2 天到期 -> 最热档

    def test_cards_show_soonest_days_with_countdown(self):
        today = render_html.datetime.now().date()
        soon = today.strftime("%Y-%m-%d")
        later_day = (today + timedelta(days=5)).strftime("%Y-%m-%d")
        health = {"_online": [{"platform": "Qoder Intl", "status": "ok", "packs": [
            {"remaining": 31, "days_left": 0.3, "expire_at": soon + " 23:59",
             "kind": "加购估算", "count_for_expiry": True},
            {"remaining": 100, "days_left": 5.4, "expire_at": later_day + " 11:07",
             "kind": "签到加购 · 领取后 30 天", "count_for_expiry": True},
        ]}]}
        html = render_html.expiry_detail_section(health)
        self.assertIn("今天", html)                   # 当天到期
        self.assertIn("5 天", html)                   # 倒计时按日期差，不按 days_left 取整
        self.assertIn("Qoder Intl", html)

    def test_card_shows_next_expiry_even_when_not_within_seven_days(self):
        health = {"tasks": [], "tokens": [], "logs": [], "_runway": {"platforms": []},
                  "_online": [{"platform": "MiniMax Code", "status": "ok", "remaining": 11000,
                               "used": 0, "total": 11000, "packs": [
                                   {"remaining": 1000, "days_left": 10.0, "expire_at": "2026-12-10 00:00",
                                    "kind": "积分包", "count_for_expiry": True}]}]}
        html = render_html.card_html(render_html.PLATFORMS[3], health)
        self.assertIn("还有 10 天过期 1,000 积分", html)
        self.assertNotIn("本期无临期积分", html)

    def test_card_shows_nearest_expiry_for_every_platform(self):
        """临期提示行统一显示最近的一个到期日，不再用"7 天内到期"窗口。"""
        health = {
            "tasks": [], "tokens": [], "logs": [], "_runway": {"platforms": []},
            "_online": [{"platform": "Qoder CN", "status": "ok", "remaining": 1692,
                         "used": 108, "total": 1800, "packs": [
                             {"remaining": 92, "days_left": 0.7,
                              "expire_at": "2026-12-01 11:05",
                              "kind": "签到加购", "count_for_expiry": True},
                             {"remaining": 1500, "days_left": 12.0,
                              "expire_at": "2026-12-12 12:00",
                              "kind": "签到加购", "count_for_expiry": True}]}]}
        html = render_html.card_html(render_html.PLATFORMS[1], health)
        self.assertIn("还有 1 天过期 92 积分", html)      # 最近的到期日，不是 7 天合计
        self.assertNotIn("7 天内到期", html)
        self.assertNotIn("1,592", html)                  # 不再把窗口合计放进行内

    def test_card_today_wording_for_zero_days(self):
        # days_left 剩不到一天按报告口径向上取整（"还有 1 天"），
        # 恰好为 0 才显示"今天过期"。
        health = {"tasks": [], "tokens": [], "logs": [], "_runway": {"platforms": []},
                  "_online": [{"platform": "Trae CN", "status": "ok", "remaining": 100,
                               "used": 0, "total": 100, "packs": [
                                   {"remaining": 100, "days_left": 0.2,
                                    "expire_at": "2026-11-30 23:59",
                                    "kind": "签到奖励", "count_for_expiry": True}]}]}
        html = render_html.card_html(render_html.PLATFORMS[4], health)
        self.assertIn("还有 1 天过期 100 积分", html)

        due_now = {"tasks": [], "tokens": [], "logs": [], "_runway": {"platforms": []},
                   "_online": [{"platform": "Trae CN", "status": "ok", "remaining": 100,
                                "used": 0, "total": 100, "packs": [
                                    {"remaining": 100, "days_left": 0,
                                     "expire_at": "2026-11-30 12:00",
                                     "kind": "签到奖励", "count_for_expiry": True}]}]}
        self.assertIn("今天过期 100 积分",
                      render_html.card_html(render_html.PLATFORMS[4], due_now))

    def test_card_empty_note_without_expiring_packs(self):
        health = {"tasks": [], "tokens": [], "logs": [], "_runway": {"platforms": []},
                  "_online": [{"platform": "MiniMax Code", "status": "ok", "remaining": 500,
                               "used": 0, "total": 500, "packs": [
                                   {"remaining": 500, "days_left": -1.0,
                                    "expire_at": "2026-11-29 00:00",
                                    "kind": "积分包", "count_for_expiry": True}]}]}
        html = render_html.card_html(render_html.PLATFORMS[3], health)
        self.assertIn("暂无到期积分", html)

    def test_empty_when_nothing_available(self):
        html = render_html.expiry_detail_section({"_online": []})
        self.assertIn("无法列出到期明细", html)


class TrendEnhancementTests(unittest.TestCase):
    """C-2：分平台余额、7/30 天对比、周报。"""

    NOW = datetime(2026, 11, 30, 12, 0, tzinfo=usage_history.TZ_CN)

    @staticmethod
    def _entry(moment, wb_remaining, qoder_remaining, wb_used_cum):
        return {"generated_at": moment, "platforms": [
            {"platform": "WorkBuddy", "remaining": wb_remaining,
             "used": wb_used_cum, "used_cum": wb_used_cum},
            {"platform": "Qoder CN", "remaining": qoder_remaining, "used": 0},
        ]}

    def _history(self):
        return [
            self._entry("2026-11-24T12:00:00+08:00", 1000, 500, 0),
            self._entry("2026-11-25T12:00:00+08:00", 900, 500, 100),
            self._entry("2026-11-27T12:00:00+08:00", 700, 450, 300),
            self._entry("2026-11-29T12:00:00+08:00", 600, 450, 400),
        ]

    def test_balance_by_platform_carries_forward(self):
        daily = usage_history.daily_series([], history=self._history(), now=self.NOW)
        series = daily["balance_by_platform"]
        self.assertEqual(sorted(series), ["Qoder CN", "WorkBuddy"])
        wb = series["WorkBuddy"]
        index = daily["days"].index("2026-11-26")
        self.assertEqual(wb[index], 900)          # 无采样日沿用上一次
        self.assertIsNone(wb[daily["days"].index("2026-11-24") - 1])
        self.assertEqual(wb[-1], 600)

    def test_period_compare_splits_current_and_previous(self):
        result = usage_history.period_compare([], history=self._history(), now=self.NOW)
        # 近 7 天：WorkBuddy 400（100+200+100）+ Qoder CN 50（450 掉到 400 前的一次采样）
        self.assertAlmostEqual(result[7]["current"], 450.0)
        self.assertIsNone(result[7]["previous"])              # 窗口之前没有可信区间
        self.assertIsNotNone(result[30]["current"])

    def test_platform_balance_grid_renders_each_platform(self):
        daily = usage_history.daily_series([], history=self._history(), now=self.NOW)
        html = render_html.platform_balance_grid(daily)
        self.assertIn("pbal-grid", html)
        self.assertIn("WorkBuddy", html)
        self.assertIn("Qoder CN", html)
        self.assertEqual(html.count('<div class="pbal"'), 2)

    def test_weekly_report_contains_platform_table(self):
        daily = usage_history.daily_series([], history=self._history(), now=self.NOW)
        health = {
            "generated_at": "2026-11-30T12:00:00+08:00",
            "_usage_daily": daily,
            "_period_stats": usage_history.period_compare([], history=self._history(), now=self.NOW),
            "_online": [
                {"platform": "WorkBuddy", "status": "ok", "remaining": 600,
                 "packs": [{"remaining": 600, "expire_at": "2026-12-26 00:05"}]},
                {"platform": "Qoder CN", "status": "ok", "remaining": 450, "packs": []},
            ],
            "_runway": {"platforms": [{"platform": "WorkBuddy", "effective_runway": 12.5},
                                      {"platform": "Qoder CN", "effective_runway": 18.0}]},
            "checks": [{"Status": "WARN", "Item": "Qoder CN", "Detail": "登录凭证即将过期"}],
        }
        name, text = weekly.build(health)
        self.assertRegex(name, r"^weekly-2026-W\d{2}\.md$")
        self.assertIn("| WorkBuddy | 600 |", text)
        self.assertIn("12-26", text)
        self.assertIn("[WARN] Qoder CN", text)
        with tempfile.TemporaryDirectory() as tmp:
            path = weekly.write(health, tmp)
            self.assertTrue(path.is_file())
            self.assertIn("签到栈周报", path.read_text(encoding="utf-8"))


class RunwayWordingTests(unittest.TestCase):
    """口径文案要与代码一致：周期额度计入消耗跑道，只是不作到期上限。"""

    def test_note_describes_cycle_quota_semantics(self):
        note = render_html.runway_note({"_runway": {"platforms": [], "alerts": []}})
        self.assertIn("计入余额和消耗跑道", note)
        self.assertNotIn("不参与跑道计算", note)

    def test_table_note_matches(self):
        health = RunwayTableTests()._health()
        html = render_html.runway_section(health)
        self.assertIn("计入消耗跑道但不作到期上限", html)
        self.assertNotIn("不参与跑道）", html)


class StackConfigTests(unittest.TestCase):
    """stack.json 是平台/任务/日志的唯一来源，配置之间不能互相指向不存在的项。"""

    def test_render_platforms_come_from_stack(self):
        self.assertEqual([item["name"] for item in render_html.PLATFORMS],
                         [item["name"] for item in stack_config.platforms()])
        self.assertEqual(render_html.LOG_PATHS,
                         {p["name"]: p["log_path"] for p in stack_config.platforms()})


if __name__ == "__main__":
    unittest.main()

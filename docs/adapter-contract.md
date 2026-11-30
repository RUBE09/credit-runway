# 采集适配器契约（Adapter Contract）

credit-runway 是**只读渲染引擎**：它把采集器导出的本地快照渲染成 HTML 报告，自身不含采集逻辑、不联网、不接触任何凭据。本文件定义采集器与引擎之间的稳定边界。

## 1. 输入契约（稳定边界）

引擎只认四个快照文件，字段以 `schema/` 下的 JSON Schema（draft 2020-12）为准：

| 文件 | Schema |
|---|---|
| `.online.json`（在线额度） | [schema/online.schema.json](../schema/online.schema.json) |
| `.health.json`（任务/凭证/日志健康） | [schema/health.schema.json](../schema/health.schema.json) |
| `.usage-history.jsonl`（消耗历史，每行一条） | [schema/usage-history.schema.json](../schema/usage-history.schema.json) |
| `.pack-state.json`（包级追踪，可选） | [schema/pack-state.schema.json](../schema/pack-state.schema.json) |

渲染 CLI 边界（长期稳定）：

```powershell
python engine\render_html.py --health <health.json> --online <online.json> --history <usage-history.jsonl> --output <report.html>
```

- `--health` 必需；`--online` / `--history` 缺省时报告自动降级（余额显示“—”、趋势留空），不会失败。
- 快照可用本仓校验器自检：

```powershell
python tools\validate.py schema\online.schema.json 你的.online.json
```

## 2. 采集器职责（online 条目）

采集器产出的 `.online.json` 必须满足如下字段契约（与 schema 逐字一致）：

<!-- fields:online.schema.json
$: generated_at online platforms
$.platforms[]: platform status remaining used total expiring expire_at source detail packs used_cum granted_cum used_unexpired total_unexpired delta
$.platforms[].packs[]: label kind remaining used total start_at expire_at days_left count_for_expiry
$.platforms[].delta: consumption granted refill waste assumed_consumed cold_start
-->

- `status` 只能取 `ok` 或 `unavailable`；非 `ok` 的行在报告中显示“未查询”，余额按缺失处理。
- 时间为字符串 `YYYY-MM-DD HH:MM`（本地时区）；未知时间用 `null`。
- 数值单位是积分；禁止 NaN / Infinity。
- `packs` 为该平台当前可见积分包；没有包时给空数组。
- `used_unexpired` / `total_unexpired` 为“未过期队列”的已用与总额（含已用完但未过期的包，已过期包整体出队）；无包级 id 的平台（如 Qoder 聚合口径）显式给 `null`，报告显示“—”，**不要用平台聚合值冒充**。
- `used` / `total` 保留平台侧原值，仅作兼容字段；报告优先用 `used_unexpired` / `total_unexpired`，只有字段缺失的旧快照才回退到它们。
- `used_cum` / `granted_cum` / `delta` 为包级追踪的累计口径，可选；报告的趋势区间差分使用它们。
- 报告的“累计已用”由引擎用 `usage-history` 全量差分计算，**不展示任何平台自报累计值**（页面也不显示口径注释）；`used` 只是其中一种输入。

健康快照的字段契约（采集器同样要满足）：

<!-- fields:health.schema.json
$: generated_at overall fail_count warn_count root tasks tokens logs checks lifecycle
$.tasks[]: Task Platform State LastRun Result NextRun Missed Status
$.tokens[]: Platform Expiry Days Status Detail
$.logs[]: Platform Path Size LastWrite LastResult Status Detail Tail
$.checks[]: Category Item Status Detail
$.lifecycle[]: Item Status Detail
-->

- `Status` / `overall` 枚举为 `OK` / `WARN` / `FAIL` / `INFO`。
- `logs[].Tail` 可选：内联的日志末尾（脱敏后）；缺失时引擎尝试按 `root` + `Path` 读本地日志。

历史与追踪状态：

<!-- fields:usage-history.schema.json
$: v generated_at platforms
$.platforms[]: platform remaining used total expire_at used_cum granted_cum
-->

<!-- fields:pack-state.schema.json
$: version platforms updated_at
$.platforms{}: cumulative_used cumulative_granted packs
$.platforms{}.packs{}: used remaining expire_at active
-->

- `v` 为行内 schema 版本（当前 `2`），legacy 行可以没有 `v`。
- `pack-state.json` 可整体缺省；缺省时 `used_cum` 不可用，累计与趋势的对应区间退回余额差估算。

## 3. 只读与凭据安全

- 凭据只存在于采集器自己的进程与机器上；**引擎不接收、不存储、不转发任何 token / cookie / 登录态**。
- 引擎纯本地渲染，不发起任何网络请求；报告是自包含静态 HTML。
- 建议采集器只做只读查询；导出前按 [tools/import_data.py](../tools/import_data.py) 的思路自行脱敏：去掉本机绝对路径、账号 / 设备 ID 与可枚举的包 ID。

## 4. 平台条款免责

各平台的查询接口、额度规则与活动政策随时可能变化，并受其服务条款约束。本项目不提供绕过平台规则的能力，也不对额度、领取结果或账号状态作任何承诺；使用前请自行阅读并遵守对应平台的条款。

## 5. 参考实现

**本仓不含采集器。** 采集器的参考实现维护在私有环境，不随本仓发布；“是否随仓发布通用采集 runner”属于尚未裁决的决策项（见 BLOCKED 记录）。

# credit-runway

**积分跑道与到期治理的只读报告引擎**：把一份本地快照（任务健康、在线额度、积分包、消耗历史）渲染成自包含的 HTML 报告——平台卡片、余额与跑道、3 / 7 / 15 / 30 天到期、到期明细、积分趋势、积分量化与离线诊断。

边界：本仓库**不包含任何签到 / 领取 / 刷新 token 的逻辑，也不接触凭据**；它只消费你导出的 JSON 快照。各平台的自动签到与额度领取受其服务条款约束，本项目不提供也不建议绕过任何平台规则；额度、活动与政策可能随时变化，以各平台官方为准。

## 看看示例

- 生成好的示例报告：[examples/demo-report.html](examples/demo-report.html)（全部为脱敏示例数据，双击即可查看）
- 输入契约：[schema/](schema/)（health / online / usage-history / pack-state 四份 JSON Schema）与 [docs/adapter-contract.md](docs/adapter-contract.md)（采集器职责、只读边界与平台条款免责）

## 三条命令

要求：Windows + Python 3.11+，仅标准库，无第三方依赖。

```powershell
# 1) 跑测试
python -m unittest discover -s tests

# 2) 用示例数据渲染报告
python engine\render_html.py --health examples\health.json --online examples\online.json --history examples\usage-history.jsonl --output examples\demo-report.html

# 3) 把自己的数据喂进来（从任意 monitoring\reports 目录导入并脱敏）
python tools\import_data.py --reports C:\path\to\monitoring\reports
```

`tools\import_data.py` 读取 `monitoring\reports` 下的 `.health.json`、`.online.json`、`.usage-history.jsonl`、`.pack-state.json`，把本机绝对路径、用户 / 设备 ID、包 ID 脱敏并合成化后写到 `examples\`（可用 `--out` 指定其他目录）；同一输入重复运行输出一致。

## 输入快照

引擎只读四个 JSON / JSONL 文件（生成方式取决于你自己的采集端）：

- `.health.json`：任务、凭证到期、日志摘要的整体健康检查结果；
- `.online.json`：各平台在线额度、积分包与到期时间；
- `.usage-history.jsonl`：按时间追加的余额 / 消耗快照（可选，缺省时趋势区降级）；
- `.pack-state.json`：包级追踪状态（可选；采集侧用它写入 `used_cum` 精确计数器，报告的“累计已用”估算与趋势差分都会用到）。

`stack.json` 定义平台、任务、阈值与跑道轴——照着现有结构改即可适配你自己的平台集。

快照自检（零依赖）：

```powershell
python tools\validate.py schema\online.schema.json examples\online.json
```

## 许可与免责

MIT License（见 [LICENSE](LICENSE)）。本项目不对任何平台的额度、活动或政策作承诺；使用前请自行阅读并遵守各平台服务条款。

# 冻结标记清单（UI 改造期不可变更）

本文件由 V-0 阶段从判卷测试逐条提取，是 UI 改造的硬边界：**下列结构标记与文案一个都不许改名、删除或改变嵌套位置**。
新增类名、新增装饰元素、新增属性不受限制（只增不改）。

来源：
- `tests/test_engine.py`（credit-runway，从私仓 `monitoring/tests/test_monitoring.py` 逐字提取）
- `tests/test_demo_render.py` + `tests/test_schema_validation.py`（整页渲染与结构闭合）

---

## 1. 整页渲染级（fixture 报告，`test_demo_render.py` / 私仓 `test_report_consistency.py`）

| 冻结项 | 测试断言 | 说明 |
|---|---|---|
| `<!doctype html>` | 存在（大小写不敏感） | 页面必须以 doctype 开头 |
| `<style>` / `<script>` 内联 | 存在，且无 `<script ... src=`、无 `<link ... rel="stylesheet"`、无 `<img ... src=` | 自包含红线 |
| 标签闭合 | `html.parser` 栈式校验零错误 | 新增元素必须闭合 |
| `<table class="runway-table">` | 正则 `class="runway-table"` 精确匹配 | 跑道表容器 |
| 跑道表列序 | `td[0]`=平台名，`td[3]`=余额，`td[4..7]`=3/7/15/30 天到期，`td[8]`=跑道提示（"未查"） | 列序一变一致性测试即红 |
| `<table class="quant-table">` | 精确匹配 | 量化表容器 |
| 量化表列序 | `td[0]`=平台名，`td[1]`=余额 | |
| `<article class="card…">` | 正则 `<article class="card[^"]*"` | 平台卡片容器，`card` 必须是第一个类名 |
| 卡片内 `<div class="platform">` | 精确匹配，内容 = 平台名 | 一致性测试按此抓名 |
| 卡片内 `<div class="credit">` | 精确匹配，内容 = 余额文本 | 一致性测试按此抓值 |
| 文案 `本次未查询在线额度` | 无在线数据时出现 | 降级文案 |
| 文案 `未查询` | 无在线数据时出现 ≥5 次 | 卡片降级标签 |

## 2. 区块渲染级（单元测试直接调用渲染函数）

### `today_usage_block`（今日积分变化）
- `class="today-row` 出现次数必须精确（测试用 7）
- `class="today-empty">—` 出现次数必须精确（测试用 9）——**注意：该字符串包含 `class="today-empty">` 与紧随的 `—`，中间不得插入任何标签或空白**
- 存在 `today-pos`、`today-neg`
- 无样本时不得出现 `today-table`

### `runway_section`（跑道与到期治理）
- `class="num e3"`、`class="num e3 is-zero"`、`class="num e30 is-zero"` 等**精确字符串**（类名顺序不可换）
- `<th class=` + `<th>` 合计必须 = 9（新增表头即红）
- `class="runway-hint` 后可被 `>` 切出纯文本标签，且长度 ≤2

### `card_html`（平台卡片）
- 存在 `card-expiry-note`、`expiry-slot`

### `expiry_detail_section`（到期明细）
- 存在 `expiry-cards`
- `<article class="exp-card"` 计数等于有在线数据的平台数（Trae unavailable 时跳过）
- 到期柱 SVG `viewBox="0 0 344 92"` 精确匹配
- 最热档颜色写作 `--tone:#f43f5e`（无空格）

### `platform_balance_grid`（分平台余额）
- 存在 `pbal-grid`
- `<div class="pbal"` 计数 = 平台数

## 3. 文案级冻结（改动样式时不得顺手改文案）

`今日积分变化`、`近三日积分变化`、`3天到期`、`3/7/15/30`、`未查`、`周期额度 500`、`还有 N 天`、`过期 X 积分`、`日期未知`、`更晚`、`今天`、`N 天`、`尚无趋势样本`、`今日尚无实测样本`、`本次未查询在线额度`。

## 4. 允许的改动

- 新增类名（可挂在任意既有元素上，如 `data-platform`、`data-label`、`chart-hit`）
- 新增属性（`data-*`、`tabindex`、`aria-*`）
- 新增元素（tooltip 层、返回顶部按钮、主题切换按钮、图例说明）
- 既有元素的 CSS 样式、层叠、动画
- 既有元素的**外层**再包一层容器（前提：不改变上述冻结字符串的文字内容）

**不允许**：改冻结类名、改类名顺序、改表头数量、改列序、改冻结文案、外链任何资源。

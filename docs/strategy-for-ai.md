# 面向大模型的当前工具完整重建规格

## 你的任务

请重建一个本地运行的 **A 股质量成长回撤策略工具**。本规格描述的是当前实现应具备的功能和实际行为，不是下一版优化建议。除非规格明确允许配置，否则不要自行统一、简化或改变三种回测模式之间的差异。

目标成果应满足：

- 能通过 Streamlit 页面同步本地数据、运行回测、查看指标和导出报告。
- 能以 DuckDB 为唯一回测数据源，以 Tushare 为同步来源。
- 能运行 `单次回测`、`循环交易`、`自动寻优` 三种模式。
- 能准确处理前复权、历史名称/ST 资格、财务公告时点、流动性、涨跌停不可成交、交易费用和基准对比。
- 能体现本文最后所列验收行为。

## 一、技术栈与工程结构

### 1. 技术栈

```text
Python 3
pandas >= 2.0
duckdb >= 0.10
streamlit >= 1.32
altair >= 5.0
tushare >= 1.4
openpyxl >= 3.1
pytest >= 8.0
```

### 2. 建议保留的目录职责

```text
app.py
  Streamlit 入口，负责页面、控件、会话结果和进度展示。

strategy_tool/models.py
  参数结构、成本模型、DataBundle、BacktestResult。

strategy_tool/backtest.py
  单次回测、四层拆解、共同筛选、交易模拟、指标与漏斗。

strategy_tool/cycle_trading.py
  循环交易状态机、滚动观察高点、冷却与并行分批。

strategy_tool/parameter_sweep.py
  参数网格、滚动日期场景、自动寻优、排序、并行组合执行。

strategy_tool/storage.py
  DuckDB 表读写、数据状态、加载 DataBundle、基准和指数读取。

strategy_tool/tushare_client.py
  Tushare 拉取、重试、暂停、断点记录、周/月聚合。

strategy_tool/exports.py
  CSV 与 Excel 输出。

strategy_tool/config.py
  本地路径、token、同步暂停标记。

strategy_tool/display.py
  内部字段到中文显示名的映射。

strategy_tool/calculations.py
  年化收益和区间天数等计算。

strategy_tool/sync_progress.py
  同步已用时间和预计剩余时间。
```

### 3. 本地文件

```text
.local/config.json              保存 tushare_token
.local/sync_pause.flag          存在时请求暂停同步
data/a_share_strategy.duckdb    本地数据库
exports/                        导出目录
```

这些文件属于本地状态，不应随代码发布或提交密钥。

### 4. 安装与运行入口

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run app.py
.venv/bin/python -m pytest
```

可另行提供 `scripts/dev_app.sh` 用于启动、查看状态和重启本地页面，并提供 `scripts/check_sync_status.py` 用于命令行查看数据覆盖情况。

## 二、界面要求

### 1. 应用框架

- 页面标题：`A股质量成长回撤策略工具`。
- Streamlit 使用宽屏布局。
- 页面包含四个页签：`回测`、`指数行情`、`数据管理`、`设置`。

### 2. 回测页

左侧参数区域至少包含：

- 回测模式：`单次回测`、`循环交易`、`自动寻优`。
- 循环交易和自动寻优的进程数：`1`、`2`、`3`、`4`，页面默认 `2`。
- 日期、回撤触发 `x%`、止盈 `y1%`、可选止损 `y2%`。
- 可选买入均线确认：`关闭`、`MA5`、`MA10`、`MA30`。
- 单次回测可选择是否额外生成策略拆解。
- 循环交易具有滚动观察窗口年数、冷却交易日、单股最多轮次、单股每年最多轮次，以及在启用均线时可选的 `严格`/`宽松`确认模式。
- 可选“止盈后卖出确认”，并展示卖出确认 MA 天数和回落比例输入项。注意：循环交易当前实际退出语义与这两个输入项不相同，见后文。
- 质量成长筛选开关及数值输入。
- 交易成本输入：佣金率、印花税率、滑点 bps。

回测结果区域包含：

- 核心指标：总净收益、最大资金占用、最大资金收益率、账户年化收益率、交易数、累计买入金额、交易费用合计、未平仓数量、胜率、盈亏比。
- 页签：`信号漏斗`、`基准对比`、`策略拆解`、`交易明细`、`复盘分析`、`指数走势`、`导出`。
- 如果历史名称未覆盖回测区间，在信号漏斗处警告：长期回测的 ST 判断存在前视偏差。
- 循环交易漏斗提示：资格阶段及以前按股票数统计，触发及以后按信号尝试/成交次数统计，后者可以大于股票数。

### 3. 指数行情页

- 可选起始日期与结束日期。
- 展示本地已同步指数真实收盘点位折线图。
- 内置四种指数：

| 代码 | 中文名 |
| --- | --- |
| `000001.SH` | 上证指数 |
| `000300.SH` | 沪深 300 |
| `000905.SH` | 中证 500 |
| `000852.SH` | 中证 1000 |

### 4. 数据管理页

- 显示基础信息状态、股票数量和最近同步时间。
- 显示历史名称状态、记录数和最近同步时间。
- 显示按年份评估的数据状态矩阵：交易日历、日线数据、每日指标、财务指标、利润表、资产负债表、现金流量表、指数行情。
- 允许选择同步日期区间。
- 提供按钮：`同步基础信息`、`同步交易日历`、`同步历史名称`、`同步日线数据`、`同步核心财务`、`补齐扩展财务`、`同步指数行情`。
- 提供`请求暂停同步`和`继续同步`；暂停在当前接口请求结束后生效。
- 日线和财务同步展示进度、下载耗时、预计剩余、写入量、跳过量和失败数。

### 5. 设置页

- 输入和保存 Tushare token。
- token 保存到本机 `.local/config.json`，字段名为 `tushare_token`。

## 三、本地数据模型与同步

### 1. DuckDB 表

| 表名 | 用途 | 关键字段 |
| --- | --- | --- |
| `stock_basic` | 股票元数据 | `ts_code`, `name`, `industry`, `market`, `list_date`, `delist_date`, `list_status` |
| `namechange` | 历史名称 | `ts_code`, `name`, `start_date`, `end_date` |
| `trade_cal` | 交易日历 | `exchange`, `cal_date`, `is_open` |
| `prices` | 个股日线、复权、涨跌停 | `ts_code`, `trade_date`, `open`, `high`, `low`, `close`, `amount`, `adj_factor`, `up_limit`, `down_limit` |
| `weekly_prices` | 日线聚合周线 | 行情聚合字段 |
| `monthly_prices` | 日线聚合月线 | 行情聚合字段 |
| `daily_basic` | 日度估值和换手 | `ts_code`, `trade_date`, `pe_ttm`, `pb`, `total_mv`, `circ_mv`, `turnover_rate` |
| `fina_indicator` | 财务指标 | `ts_code`, `ann_date`, `roe`/`q_roe`/`roe_dt`, `revenue_yoy`/`tr_yoy`/`or_yoy`, `profit_yoy`/`netprofit_yoy`/`dt_netprofit_yoy`, `ocf_to_profit`, `debt_to_assets`, `grossprofit_margin`, `netprofit_margin`, `eps`, `dt_eps` |
| `income` | 利润表 | `ts_code`, `ann_date` 或 `f_ann_date`, `n_income_attr_p` |
| `balancesheet` | 资产负债表存储 | 同步保存；当前核心筛选不直接读取 |
| `cashflow` | 现金流量表存储 | 同步保存；当前核心筛选不直接读取 |
| `index_prices` | 指数日行情 | `ts_code`, `trade_date`, `close` |
| `update_log` | 同步写入日志 | 模块、区间、行数、时间 |
| `sync_progress` | 断点续传状态 | 模块、任务项、请求区间、状态、错误 |

### 2. Tushare 同步行为

- `stock_basic`：读取 `L`、`D`、`P` 三类上市状态，按 `ts_code` 更新。
- `namechange`：按每只股票调用历史名称接口，按 `ts_code + start_date + name` 更新，并记录请求区间完成状态。即使接口返回空记录，成功请求也可证明该股票该同步任务已检查。
- `trade_cal`：使用上交所交易日历。
- `prices`：按交易日同步 `daily`、`adj_factor`、`stk_limit` 后合并写入。
- `daily_basic`：按交易日同步并写入。
- `weekly_prices`、`monthly_prices`：在日线同步后从日线聚合。
- 财务数据：按股票拉取 `fina_indicator`、`income`、`balancesheet`、`cashflow`。
- `index_prices`：调用指数日线接口写入四个内置指数。

命令行同步脚本至少支持：

```bash
.venv/bin/python scripts/sync_data.py --start YYYYMMDD --end YYYYMMDD --module basic
.venv/bin/python scripts/sync_data.py --start YYYYMMDD --end YYYYMMDD --module names
.venv/bin/python scripts/sync_data.py --start YYYYMMDD --end YYYYMMDD --module calendar
.venv/bin/python scripts/sync_data.py --start YYYYMMDD --end YYYYMMDD --module daily
.venv/bin/python scripts/sync_data.py --start YYYYMMDD --end YYYYMMDD --module financial_core
.venv/bin/python scripts/sync_data.py --start YYYYMMDD --end YYYYMMDD --module financial_extra
.venv/bin/python scripts/sync_data.py --start YYYYMMDD --end YYYYMMDD --module financial
.venv/bin/python scripts/sync_data.py --start YYYYMMDD --end YYYYMMDD --module all
```

`all` 同步基础信息、历史名称、交易日历、日线/每日指标和完整财务数据；当前不从命令行同步指数行情，指数行情由数据管理页按钮触发。

### 3. 续传、错误与状态

- Tushare 超时时间为 `60` 秒。
- 可重试错误默认重试 `3` 次；普通重试等待为第 `n` 次失败后 `3 * n` 秒，频率限制等待 `65` 秒。
- 财务请求间隔为 `0.4` 秒。
- 重复运行相同同步区间时，应跳过数据库和同步记录已经证明完整的项，并补失败或不完整项。
- 同步状态报告应识别缺失开市日、疑似不完整日期、每年覆盖状态与历史名称覆盖情况。

## 四、核心对象与参数

### 1. 输入与输出对象

```python
DataBundle(
    prices,
    stock_basic,
    daily_basic,
    fina_indicator,
    income,
    balancesheet,
    cashflow,
    namechange,
    historical_name_complete,
)

BacktestResult(
    layer,
    layer_label,
    trades,
    signals,
    funnel,
    logs,
    metrics,
    equity_curve,
    methodology,
)
```

有数据的正常运行结果中，`methodology` 至少记录：

```python
{
    "historical_name_complete": bool,
    "dynamic_listing_eligibility": True,
    "min_listing_days": 250,
}
```

### 2. 单次回测参数

底层 `BacktestParams` 结构：

```python
observation_start: str
observation_end: str
buy_start: str
buy_end: str
trade_end: str
x_pct: float = 70.0
take_profit_pct: float = 20.0
stop_loss_pct: float | None = None
min_listing_days: int = 250
liquidity_window: int = 60
liquidity_amount_yuan: float = 30_000_000.0
amount_unit: str = "thousand_yuan"
exclude_st: bool = True
exclude_bj: bool = True
use_liquidity_filter: bool = True
use_quality_filter: bool = True
buy_ma_window: int | None = None
use_sell_confirmation: bool = False
sell_confirmation_ma_window: int = 10
sell_confirmation_pullback_pct: float = 10.0
limit_tolerance_pct: float = 0.001
benchmark_codes: tuple[str, ...] = ("000300.SH", "000905.SH")
```

页面中的单次回测默认与底层备用默认并非完全相同：页面默认 `x_pct = 30.0`、`take_profit_pct = 60.0`、不启用止损。

### 3. 循环交易参数

```python
buy_start: str
buy_end: str
trade_end: str
x_pct: float = 70.0
observation_years: int = 3
buy_ma_window: int | None = None
entry_confirm_mode: str = "strict"  # "strict" 或 "loose"
cooling_days: int = 20
max_trades_per_stock: int = 99
max_trades_per_stock_per_year: int = 99
take_profit_pct: float = 20.0
stop_loss_pct: float | None = None
min_listing_days: int = 250
liquidity_window: int = 60
liquidity_amount_yuan: float = 30_000_000.0
amount_unit: str = "thousand_yuan"
exclude_st: bool = True
exclude_bj: bool = True
use_liquidity_filter: bool = True
use_quality_filter: bool = True
use_sell_confirmation: bool = False
sell_confirmation_ma_window: int = 10
sell_confirmation_pullback_pct: float = 10.0
limit_tolerance_pct: float = 0.001
benchmark_codes: tuple[str, ...] = ("000300.SH", "000905.SH")
```

页面循环交易默认：`x_pct = 70.0`、`observation_years = 3`、`cooling_days = 20`、`take_profit_pct = 60.0`、不启用止损。

### 4. 质量阈值

底层 `QualityThresholds` 默认值：

```python
min_roe = 5.0
min_revenue_yoy = -20.0
min_profit_yoy = -30.0
max_debt_to_assets = 80.0
min_ocf_to_profit = -0.30
use_min_roe = True
use_min_revenue_yoy = True
use_min_profit_yoy = True
use_max_debt_to_assets = True
use_min_ocf_to_profit = True
exclude_loss_companies = True
max_pe_industry_percentile = 0.90
max_pb_industry_percentile = 0.90
require_financial_snapshot = True
```

当前页面构建该对象时将 `min_roe` 输入默认设为 `1.0`；其余可见质量阈值为 `-20.0`、`-30.0`、`80.0`、`-0.30`，且全部筛选开关和“必须有已公告财务数据”“剔除亏损公司”默认开启。因此重建页面时，页面运行产生的默认 ROE 门槛应为 `1%`，不能误用类的备用 `5%`。

`max_pe_industry_percentile` 与 `max_pb_industry_percentile` 存在于当前数据结构中，但当前筛选流水线并未把它们作为剔除门槛；PE/PB 仅参与估值得分。

### 5. 成本模型

```python
commission_rate = 0.00025
min_commission = 5.0
stamp_duty_rate = 0.0005
transfer_fee_rate = 0.00001
slippage_bps = 5.0
```

计算：

```text
执行买价 = 模拟买价 * (1 + 滑点bps / 10000)
执行卖价 = 模拟卖价 * (1 - 滑点bps / 10000)，未平仓盯市不扣卖出滑点
买入费用 = max(买入金额 * 佣金率, 最低佣金) + 买入金额 * 过户费率
卖出费用 = max(卖出金额 * 佣金率, 最低佣金) + 卖出金额 * (过户费率 + 印花税率)
```

页面允许修改佣金率、印花税率、滑点；最低佣金与过户费继续使用模型默认值。

## 五、共同数据处理与筛选规则

### 1. 前复权价格

在回测载入区间内，按股票找到最新可用 `adj_factor` 作为锚点。对每个交易日：

```text
adj_ratio = 当日 adj_factor / 锚点 adj_factor
open_adj = open * adj_ratio
high_adj = high * adj_ratio
low_adj = low * adj_ratio
close_adj = close * adj_ratio
down_limit_adj = down_limit * adj_ratio
up_limit_adj = up_limit * adj_ratio
```

策略的高点、回撤、均线、止盈止损均使用调整后价格。Tushare `amount` 默认按千元转换为元：`amount_yuan = amount * 1000`。

### 2. 基础股票池与历史时点资格

基础股票池首先剔除：

- 股票代码以 `.BJ` 结尾的北交所股票，若 `exclude_bj = True`。
- 本地 `prices` 中没有任何行情的股票。

上市和 ST 判断不在固定的买入期开始日一次性完成，而按候选日期动态完成：

```text
listing_eligible_date = list_date + min_listing_days 个自然日
date_range_pass = 候选日期 >= listing_eligible_date
                  且 (delist_date 为空 或 候选日期 <= delist_date)
```

历史名称判定：

- 若 `namechange` 存在该股票且候选日期位于某个名称生效区间，使用该区间的 `name`。
- 否则退回 `stock_basic.name`。
- 若 `exclude_st = True`，名称匹配 `ST`、`*ST` 开头或包含退市标志 `退` 的候选日不可参与。

买入窗口内从未有可参与日的股票，应在日志中区分：

- `买入期结束前上市未满 250 天`。
- `买入期内已退市或没有可交易日期`。
- `买入期内仅处于 ST、*ST 或退市名称状态`。

### 3. 流动性

对每只股票按日期排序，计算信号日之前成交额的滚动平均：

```text
avg_amount_yuan = amount_yuan.shift(1).rolling(liquidity_window, min_periods=min(20, liquidity_window)).mean()
```

默认 `liquidity_window = 60`，页面阈值默认 `30_000_000` 元。阈值为 `0` 时直接通过。

### 4. 财务快照与未来数据防护

对每一有效信号日：

- 从 `fina_indicator` 中取同股票 `ann_date <= signal_date` 的最后一条已公告记录。
- 从 `income` 中取同股票 `ann_date <= signal_date` 的最后一条已公告记录。
- 从 `daily_basic` 中优先取信号日相同日期记录，缺少时取此前最后记录。

不得使用信号日之后才公告的财务数据。

行业名称包含 `银行|证券|保险|金融|多元金融` 时认定为金融行业，跳过资产负债率上限约束。

### 5. 顺序质量筛选

筛选按顺序执行，并只记录第一个失败原因：

1. 历史时点上市/名称资格。
2. 可选均线确认。
3. 可选流动性门槛。
4. 若要求财务快照，必须已有 ROE、营收同比或利润同比中的至少一项已公告指标。
5. 可选最低 ROE。
6. 可选最低营收同比。
7. 可选最低利润同比。
8. 可选最低现金流/利润。
9. 可选最高资产负债率，金融行业跳过。
10. 可选剔除亏损公司：优先用归母净利润 `n_income_attr_p <= 0`，缺失时用 `eps` 或 `dt_eps <= 0`。
11. 可成交性判断。

若某项质量指标本身缺失，当前实现不会仅因该项缺失而剔除；“必须有已公告财务数据”门槛负责排除完全没有主要财务快照的信号。

### 6. 质量评分

质量评分用于展示和同日信号排序，不是额外硬性门槛：

```text
盈利原始值 = roe、grossprofit_margin、netprofit_margin 的行均值
成长原始值 = revenue_yoy、profit_yoy 的行均值
盈利能力得分 = 盈利原始值在候选信号中的百分位 * 100
成长得分 = 成长原始值在候选信号中的百分位 * 100
PE/PB 行业百分位 = 按行业、从低到高排名
估值得分 = (1 - PE 与 PB 行业百分位的均值) * 100
质量得分 = 盈利能力得分 * 0.40 + 成长得分 * 0.30 + 估值得分 * 0.30
```

分项无法计算时，得分按 `50` 参与合成。

## 六、单次回测与策略拆解

### 1. 固定观察期价格信号

参数定义三个区间：

- `observation_start` 至 `observation_end`：寻找高点。
- `buy_start` 至 `buy_end`：寻找买入信号。
- 至 `trade_end`：管理持仓和盯市。

算法：

1. 对通过基础股票池且买入窗口内至少有一个合格日期的股票，在观察期内取最高 `close_adj` 及其日期作为 `observation_high`。
2. 计算 `trigger_price = observation_high * x_pct / 100`。
3. 在买入期内选出 `low_adj <= trigger_price` 且候选日期资格通过的记录；每只股票只保留首次触价日 `first_touch_date`。
4. 未启用买入均线时，首次触价日即 `signal_date`，`buy_price = min(open_adj, trigger_price)`。
5. 启用 `MA5`、`MA10` 或 `MA30` 时，从首次触价日到买入期结束寻找最早确认日，确认日必须同时满足：

```text
close_adj > 对应周期的 close_adj 简单移动平均
low_adj <= 首次锁定的 trigger_price
历史时点资格仍通过
```

确认日成为 `signal_date`，并按 `min(open_adj, trigger_price)` 模拟买入。找不到确认日时，记录“均线未站上”，不买入。

### 2. 可成交性

- 未启用买入均线时，以 `trigger_price` 检查是否接近 `down_limit_adj`。
- 启用买入均线时，以确认日计算出的 `buy_price` 检查。
- 若 `检查价 <= down_limit_adj * (1 + 0.001)`，视为跌停或接近跌停，不能成交。

### 3. 单次交易退出

持有行情只从 `trade_date > signal_date` 开始，即近似 A 股 T+1。

完整策略层的退出规则：

```text
take_price = buy_price * (1 + take_profit_pct / 100)
stop_price = buy_price * (1 - stop_loss_pct / 100)，未启用止损时不存在
```

- 未开启卖出确认：
  - 任一持有日 `low_adj <= stop_price` 时止损，退出价为 `min(open_adj, stop_price)`。
  - 任一持有日 `high_adj >= take_price` 时止盈，退出价为 `max(open_adj, take_price)`。
  - 同一日同时满足止盈和止损时，当前实现优先记为止损。
- 开启卖出确认：
  - 日内 `high_adj >= take_price` 后，该交易进入已触发止盈观察状态。
  - 在已触发状态下，当日或后续日若 `close_adj < 卖出确认MA` 或 `close_adj < take_price * (1 - 回落比例)`，按该日 `close_adj` 退出。
  - 止损仍优先于止盈确认。
- 到 `trade_end` 仍未退出：以最后可用 `close_adj` 盯市，标记为未平仓；未平仓不收卖出费用、不扣卖出滑点。
- 若信号后没有 T+1 行情：以可用最后收盘价记录“缺少T+1数据盯市”。

### 4. 买入股数

```text
代码以 688 或 689 开头：200 股
其他代码：100 股
```

### 5. 四层策略拆解

单次回测可额外输出四层结果：

| 层级代码 | 中文名 | 纳入条件与退出 |
| --- | --- | --- |
| `price` | 纯价格回撤 | 价格、均线和可成交性；不执行止盈止损，持有至盯市 |
| `liquidity` | 价格+流动性 | 再加入成交额门槛；不执行止盈止损 |
| `quality` | 价格+流动性+财务质量 | 再加入质量门槛；不执行止盈止损 |
| `full` | 完整止盈止损 | 完整筛选，并执行止盈、止损、卖出确认规则 |

## 七、循环交易状态机

循环交易不是把单次回测重复调用，而是每只股票各自运行状态机。

### 1. 滚动观察高点

对每个候选交易日，仅使用该日期之前的数据，窗口为此前 `observation_years * 365` 个自然日，窗口起点可包含、当前日不包含：

```text
rolling_observation_high = 窗口内最高 close_adj
cycle_trigger_price = rolling_observation_high * x_pct / 100
```

### 2. 触发、确认与下一日买入

1. 在买入窗口内寻找 `low_adj <= cycle_trigger_price` 的触价日。
2. 未启用买入 MA：触价日即确认日。
3. 启用买入 MA 后：
   - `strict` 严格模式：确认日必须 `close_adj > MA` 且再次 `low_adj <=` 已锁定触发价。
   - `loose` 宽松模式：确认日只须 `close_adj > MA`，无需再次触价。
4. 确认日后的下一交易日才尝试买入，实际买入日必须不晚于 `buy_end`。
5. 下一交易日成交价格：

```text
若 open_adj <= trigger_price：actual_buy_price = open_adj
否则若 low_adj <= trigger_price：actual_buy_price = trigger_price
否则本次不成交，继续寻找机会
```

### 3. 确认日与实际买入日的校验口径

此处必须保留当前实现的时点差异：

- 流动性平均成交额来自**确认日**已有的历史成交额。
- 财务和估值快照按**确认日**匹配，只使用确认日及此前已公告数据。
- 上市满天数、历史名称/ST 状态按**实际买入日**再次检查。
- 接近跌停的可成交性检查使用**实际买入日**的开盘价和跌停价。

### 4. 平仓、冷却与再次入场

- 平仓后，从卖出日开始计算冷却期；冷却期以交易日数量计。
- 冷却结束后的下一可扫描日期，状态机才重新寻找新触发。
- 可限制 `max_trades_per_stock` 和 `max_trades_per_stock_per_year`。
- 年度轮次按实际买入日期所在年份计算。
- 一旦最后一笔仓位到交易截止日仍未平仓，该股票不再继续寻找下一轮。
- 某次因流动性未达标而失败时，可跳到后续首个流动性达标日重试；因质量条件失败时，可跳到下一次新财务公告日期重试。

### 5. 循环交易退出规则

循环交易从实际买入日后的行情执行退出：

- 未启用卖出确认：止盈按 `high_adj >= take_price`，止盈价为 `max(open_adj, take_price)`；止损按 `low_adj <= stop_price`，止损价为 `min(open_adj, stop_price)`。
- 启用卖出确认时，当前实现不是单次回测的“触达后等待 MA/回落”逻辑，而是当 `close_adj >= take_price` 时按该日收盘价退出，退出原因记录为`止盈-收盘确认`。
- 虽然循环交易结果中保留 `sell_confirmation_ma_window` 和 `sell_confirmation_pullback_pct` 字段，当前这两个数值不参与上述循环退出判断。重建当前工具时必须保留这一事实，不可擅自替换成单次回测逻辑。

### 6. 并行执行

- `process_count = 1` 时串行处理所有股票。
- `process_count` 为 `2`、`3` 或 `4` 时，按股票分批，使用进程池运行状态机。
- 串行与并行应产生等价交易结果，并报告批次进度。

## 八、自动寻优

自动寻优调用的是**单次回测完整策略**，不是循环交易。

### 1. 参数组合

可固定或范围生成的参数：

- `x_pct`。
- `take_profit_pct`。
- `stop_loss_pct`，范围模式可包含“不止损”。
- 近 60 日平均成交额阈值。
- 买入均线：固定值或 `关闭`/`MA5`/`MA10`/`MA30` 组合。
- 卖出确认相关参数作为当前基准设置携带到组合。

任一次自动寻优最多允许 `200` 组唯一参数组合；超过时给出错误，不运行。

### 2. 滚动日期场景

用户输入滚动起始日期、滚动结束边界、观察期年数、买入期年数、交易期年数。每次场景按下式生成，随后起点每年向后移动一年：

```text
observation_start = 当前游标
observation_end = 当前游标 + 观察期年数
buy_start = observation_end
buy_end = buy_start + 买入期年数
trade_end = buy_end + 交易期年数
```

仅要求 `observation_end` 不超过滚动结束边界；交易期可能延伸到该边界之后。

### 3. 输出

- 可用 `1` 至 `4` 个进程执行参数组合。
- 展示“按年化收益”“按最大资金收益”“全部组合”三张表。
- 用户可以选中某组查看完整结果、基准、明细和导出。
- 页面默认展示 Top `20`，允许修改。

## 九、指标、漏斗、基准和导出

### 1. 交易指标

以所有交易净损益计算：

```text
总净收益 = 所有 net_pnl 之和，包括未平仓盯市价值
累计买入金额 = 所有 (buy_value + buy_fee) 之和
交易费用合计 = 所有 buy_fee + sell_fee 之和
最大资金占用 = 任一日期仍占用的各持仓 (buy_value + buy_fee) 之和的最大值
最大资金收益率 = 总净收益 / 最大资金占用
账户年化收益率 = 最大资金收益率按 buy_start 至 trade_end 年化
等权单笔收益率 = 各笔 net_return 平均值
胜率 = net_pnl > 0 的交易占比
盈亏比 = 盈利交易平均净收益 / 亏损交易平均净亏损绝对值；无任一侧则为 0
最大回撤 = 以累计净收益 / 最大资金占用形成的收益曲线计算
```

### 2. 信号漏斗与日志

漏斗阶段依次展示：

```text
全部股票
基础股票池
买入期内可参与(上市满250天)
观察期有效高点
触发价格回撤
候选日通过上市资格
均线过滤(收盘>MA)
通过流动性
有已公告财务数据
通过 ROE
通过营收同比
通过利润同比
通过现金流质量
通过资产负债率
剔除亏损公司后
可成交
实际买入
```

日志只记录每只信号首次失败阶段和原因，并包含基础池/资格被拒的股票。循环交易从触发后按每一次信号尝试统计，因此漏斗后段数量可能超过前段股票数。

### 3. 基准对比

- 对比区间为 `buy_start` 至 `trade_end`。
- 指数起点取开始日之后第一个已有行情日，终点取截止日之前最后一个已有行情日。
- 显示指数区间涨幅、年化涨幅、策略区间收益、超额收益与是否跑赢。
- 页面允许手工输入自定义基准名称、起始点位与结束点位。

### 4. 导出

提供：

- 交易明细 CSV，编码为带 BOM 的 UTF-8。
- 单次/循环 Excel 报告，工作表至少包含：`核心指标`、`信号漏斗`、`交易明细`、`剔除日志`、`收益曲线`、`回测口径`；有参数和本地指数时包含 `基准对比`、`指数走势`；执行拆解时包含 `策略拆解`。
- 自动寻优 Excel 报告，包含 `参数排行`、`回测口径`；有全部结果时包含 `全部信号漏斗`、`全部交易明细`、`全部剔除日志`、`全部收益曲线`、`全部基准对比`；有本地指数时包含 `指数走势`。

`回测口径`工作表必须记录：

- 上市资格按候选买入日动态判断。
- 历史名称是否完整，若不完整则注明 ST 筛选使用当前名称并存在前视偏差。
- 循环交易漏斗的统计单位说明。

## 十、重建验收清单

实现完成后至少验证以下行为：

1. 页面存在四个页签，回测模式顺序为 `单次回测`、`循环交易`、`自动寻优`。
2. 数据管理页存在历史名称同步按钮，数据加载能携带 `namechange` 与 `historical_name_complete`。
3. 股票可以在买入窗口开始后达到上市满天数，并于之后首次合格触价成交。
4. 信号日期的历史名称而非今天名称决定 ST 资格；历史名称缺失时显示风险提示。
5. 单次回测开启 MA 时，确认日必须同时重新触及锁定触发价并站上 MA。
6. 财务筛选绝不使用信号日之后公告的数据；亏损筛选优先归母净利润、缺失时使用 EPS。
7. 单次回测卖出从信号日之后开始，支持止盈、止损、卖出确认和未平仓盯市；同日止盈止损冲突按止损处理。
8. 策略拆解返回 `price`、`liquidity`、`quality`、`full` 四层。
9. 循环交易在信号确认后的下一交易日买入，严格与宽松 MA 模式结果不同，冷却后可重复入场。
10. 循环交易的实际买入日历史 ST 会拒绝成交；串行与多进程结果一致。
11. 自动寻优超过 200 组合时拒绝运行，能按年化收益和最大资金收益率排序。
12. 同步具备跳过已完成项、记录失败并再次补齐的能力；数据状态可报告年度覆盖与指数覆盖。
13. Excel 含基准与回测口径，循环结果能导出重复轮次、实际买入日、历史名称等字段。

## 十一、不得误改的现有差异

重建“当前工具”时，以下差异不是待修复问题，而是需要复现的现状：

- 页面 ROE 默认门槛为 `1%`，而直接构造底层 `QualityThresholds()` 时默认是 `5%`。
- 页面单次回测默认 `x = 30%`、止盈 `60%`；页面循环交易默认 `x = 70%`、止盈 `60%`；底层数据类默认值可不同。
- 自动寻优执行单次回测规则，不执行循环状态机。
- 单次回测在信号日模拟买入；循环交易在确认后的下一交易日尝试买入。
- 循环交易的质量与流动性快照按确认日，资格与接近跌停校验按实际买入日。
- 单次回测的卖出确认使用“止盈触达后跌破 MA 或回落”的规则；循环交易开启确认后当前只使用“收盘达到止盈价”退出。
- 命令行 `--module all` 不包含指数行情同步。

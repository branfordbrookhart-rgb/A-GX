# 当前策略文档更新实施计划

> **给执行者的要求：** 按任务逐项实施并逐项复核；实施过程中只修改本计划列出的文档文件，不覆盖工作区中已有的代码改动。

**目标：** 依据当前代码更新项目 `README.md`，并创建两份可以独立使用的中文策略说明：一份足够让另一个大模型重建当前工具，一份便于向无编程经验的人口述。

**组织方式：** 把当前 Python 代码和测试作为行为依据。`README.md` 负责项目使用入口；`docs/strategy-for-ai.md` 负责重建所需的完整行为规格；`docs/strategy-for-nontechnical.md` 负责容易听懂、容易实施的策略解释；三份文档都明确单次回测与循环交易的执行口径差异。

**相关技术：** Markdown 文档；代码依据涉及 Streamlit、DuckDB、Tushare、pandas 策略模块和现有 pytest 测试。

---

## 文件分工

- 修改：`README.md`，负责项目概览、安装、页面、数据流程、运行模式、策略摘要、操作说明和两份专题文档入口。
- 新建：`docs/strategy-for-ai.md`，负责可供另一个大模型完整重建工具的规格说明。
- 新建：`docs/strategy-for-nontechnical.md`，负责可向非技术听众直接解释的策略说明。
- 只读参考：`app.py`、`strategy_tool/models.py`、`strategy_tool/backtest.py`、`strategy_tool/cycle_trading.py`、`strategy_tool/parameter_sweep.py`、`strategy_tool/storage.py`、`strategy_tool/tushare_client.py`、`strategy_tool/exports.py` 及相关测试。

### 任务一：将 README 改写为项目入口

**文件：**
- 修改：`README.md`
- 参考：`app.py`、`scripts/sync_data.py`、`strategy_tool/models.py`、`strategy_tool/storage.py`、`strategy_tool/tushare_client.py`

- [x] **步骤一：更新产品介绍与当前页面**

写明四个 Streamlit 页面（`回测`、`指数行情`、`数据管理`、`设置`）、本地 DuckDB 与 Tushare 架构，以及三种运行模式（`单次回测`、`循环交易`、`自动寻优`）。

- [x] **步骤二：按当前命令写明数据准备和同步**

列出 `.local/config.json`、`data/a_share_strategy.duckdb`、`exports/` 和命令行用法：

```bash
.venv/bin/python scripts/sync_data.py --start 20100101 --end 20260524 --module all
.venv/bin/python scripts/sync_data.py --start 20100101 --end 20260524 --module names
.venv/bin/python scripts/check_sync_status.py --start 20100101 --end 20260524
```

明确说明：要按历史时点排除 ST、`*ST` 或退市名称，需要同步覆盖回测区间的历史名称；覆盖不完整时程序会警示长期回测存在前视偏差。

- [x] **步骤三：写入当前策略摘要与模式差异**

概括共同筛选流程：按时点判断资格、前复权价格回撤、可选均线确认、此前 60 日平均成交额、仅使用已公告财务数据、可成交性判断、退出和费用计算。明确写出：

```text
单次回测/自动寻优：使用固定观察期高点，在符合条件的信号日模拟买入。
循环交易：使用滚动观察高点，在触发/确认后的下一交易日尝试买入，并支持平仓后再次入场。
```

- [x] **步骤四：加入独立文档入口并对照页面复读**

链接 `docs/strategy-for-ai.md` 与 `docs/strategy-for-nontechnical.md`；对照 `app.py` 和 `scripts/sync_data.py` 核查写入的页面、按钮、模式及同步模块名称。

### 任务二：编写面向大模型的完整重建规格

**文件：**
- 新建：`docs/strategy-for-ai.md`
- 参考：`strategy_tool/backtest.py`、`strategy_tool/cycle_trading.py`、`strategy_tool/parameter_sweep.py`、`strategy_tool/exports.py` 与测试

- [x] **步骤一：定义重建目标和系统模块**

把文档写成可直接交给另一个大模型的实现规格，包含技术栈、目录职责、持久化状态、数据表、策略使用的输入字段，以及结果和导出对象。

- [x] **步骤二：准确描述单次回测算法**

说明前复权处理、按时点校验资格、观察期高点、触发公式、可选均线确认、成交额滚动计算、财务公告时间约束、顺序质量筛选、质量评分权重、接近跌停不可成交、手数、费用、退出、指标、漏斗、日志、策略拆解和基准对比。

- [x] **步骤三：单独描述循环交易状态机**

说明滚动自然日高点、严格/宽松均线确认、次交易日尝试买入、在确认日匹配流动性/财务快照并在实际买入日检查资格与可成交性、冷却期、单股总轮次与年度轮次限制、重复入场、多进程，以及当前与单次回测不同的卖出确认口径。

- [x] **步骤四：说明自动寻优、界面、同步、导出与验收**

包含最多 200 组组合、按年滚动日期、1 至 4 个进程、结果排序、页面控件、断点同步与覆盖警示、Excel 工作表，以及从测试中提炼的验收检查点。

### 任务三：编写可口述的通俗策略说明

**文件：**
- 新建：`docs/strategy-for-nontechnical.md`
- 参考：完成后的 `docs/strategy-for-ai.md`，保持术语一致

- [x] **步骤一：不用编程语言说明策略**

以“先排除不该买的股票 -> 找曾经强过但已大幅回落的公司 -> 检查它还健康 -> 等能成交的买点 -> 设好退出办法”为主线，并把可调阈值转成例子。

- [x] **步骤二：提供实际操作步骤并区分使用方式**

说明需要准备什么数据，如何完成一次普通复盘，循环交易有何不同，自动寻优用于解决什么问题；保留“回测是研究工具而非收益承诺”的风险提示。

- [x] **步骤三：附上可直接朗读的短版介绍**

文末写一段可直接对听众朗读的说明，仍包含回撤买入、质量检查、流动性、退出和风险。

### 任务四：依据当前代码核验文档

**文件：**
- 核验：`README.md`
- 核验：`docs/strategy-for-ai.md`
- 核验：`docs/strategy-for-nontechnical.md`

- [x] **步骤一：搜索占位内容和必需概念**

运行：

```bash
rg -n "TBD|TODO|待补|待定|历史名称|动态判断|循环交易|严格|宽松|止盈后卖出确认|自动寻优|strategy-for-ai|strategy-for-nontechnical" README.md docs/strategy-for-ai.md docs/strategy-for-nontechnical.md
```

预期：没有占位内容；必需概念出现在对应文档中。

- [x] **步骤二：只审阅本次交付文档差异**

运行：

```bash
git diff -- README.md docs/strategy-for-ai.md docs/strategy-for-nontechnical.md
```

预期：差异符合已批准结构；本次工作没有改动应用或测试文件。

- [x] **步骤三：运行现有测试，以证明文档所依据的当前代码状态**

运行：

```bash
.venv/bin/python -m pytest
```

预期：当前仓库测试通过；若工作区中预先存在的代码修改导致失败，只准确报告失败，不在此文档任务中修改代码。

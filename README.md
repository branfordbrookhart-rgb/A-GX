# A股质量成长回撤策略工具

这是一个本地运行的 A 股策略研究与回测工具，核心思路是寻找“观察期创出高点后出现较大回撤，但盈利、成长、估值和财务质量仍相对健康”的股票，并用统一交易规则做回测、拆解和导出。

项目采用 Streamlit 做交互页面，DuckDB 做本地数据仓库，Tushare 做真实行情与财务数据来源。回测统一读取本地 DuckDB 数据。

## 核心能力

- 本地 Web 界面：回测、数据管理、设置三个页面。
- 本地 DuckDB 数据仓库：默认保存到 `data/a_share_strategy.duckdb`。
- Tushare 数据同步：支持股票基础信息、交易日历、日线、复权因子、涨跌停、每日指标、财务表和指数行情。
- 断点续同步：已完成的数据会自动跳过，失败或缺口再次同步会继续补齐。
- 同步暂停与继续：页面内可请求暂停同步，当前接口请求结束后生效。
- 数据就绪检查：展示回测必需数据、可选财务表、缺失开市日、不完整日期和年度状态矩阵。
- 信号漏斗：从全部股票到实际买入，逐层解释筛选结果和剔除原因。
- 策略拆解：可比较纯价格回撤、价格+流动性、价格+流动性+财务质量、完整止盈止损四层结果。
- 参数批量对比：固定部分条件后，用逗号列表一次运行多组参数。
- 自动寻优：按核心参数网格搜索，并分别按账户年化收益率和最大资金收益率排行。
- 基准对比：内置上证指数、沪深300、中证500、中证1000，也支持页面手工录入基准。
- 导出报告：交易明细 CSV 和 Excel 回测报告。
- 自动化测试：覆盖回测规则、存储写入、同步续传、导出和进度估算。

## 项目结构

```text
.
├── app.py                    # Streamlit 应用入口
├── requirements.txt          # Python 依赖
├── strategy_tool/            # 核心业务代码
│   ├── backtest.py           # 回测、信号筛选、交易模拟、策略拆解
│   ├── storage.py            # DuckDB 建表、写入、读取、覆盖率和状态报告
│   ├── tushare_client.py     # Tushare 拉取、重试、断点续传、进度事件
│   ├── models.py             # 回测参数、成本模型、数据容器、结果结构
│   ├── parameter_sweep.py    # 参数批量对比、自动寻优和排行
│   ├── exports.py            # CSV 和 Excel 报告导出
│   ├── display.py            # 中文列名和展示映射
│   ├── calculations.py       # 年化收益等计算工具
│   └── sync_progress.py      # 同步耗时和剩余时间估算
├── scripts/
│   ├── dev_app.sh            # 启动、查看、重启本地页面
│   ├── dev_app.py            # Python 版启动脚本
│   ├── sync_data.py          # 命令行同步 Tushare 数据
│   └── check_sync_status.py  # 命令行查看数据进度和缺口
├── tests/                    # pytest/unittest 测试
├── data/                     # 本地数据库，已在 .gitignore 中忽略
├── exports/                  # 导出文件目录，已在 .gitignore 中忽略
└── .local/                   # 本地配置和运行状态，已在 .gitignore 中忽略
```

## 安装

建议使用项目内虚拟环境：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

主要依赖：

- `streamlit`：本地 Web 界面
- `duckdb`：本地数据仓库
- `pandas`：数据处理
- `tushare`：行情和财务数据源
- `openpyxl`：Excel 报告导出
- `pytest`：测试

## 运行应用

直接运行：

```bash
.venv/bin/streamlit run app.py
```

或使用项目脚本：

```bash
./scripts/dev_app.sh
./scripts/dev_app.sh status
./scripts/dev_app.sh restart
```

默认页面地址是：

```text
http://127.0.0.1:8501
```

回测页默认使用本地 DuckDB 数据。首次使用前请先在“数据管理”页同步必要数据，并通过“回测数据就绪检查”确认当前区间可回测。

## 本地配置和数据

- Tushare token 保存在 `.local/config.json`。
- 同步暂停标记保存在 `.local/sync_pause.flag`。
- 本地数据库保存在 `data/a_share_strategy.duckdb`。
- 导出目录是 `exports/`。
- 如需访问外网或 GitHub，可直接使用本机代理，代理始终开启。
- 以上本地状态、数据库、导出文件和密钥类文件均已写入 `.gitignore`。

## 数据同步

页面方式：

1. 打开“设置”页，保存 Tushare token。
2. 打开“数据管理”页，选择同步日期范围。
3. 建议第一次先同步 1 到 2 年数据，例如 `2023-01-01` 至 `2024-12-31`。
4. 确认可回测后，再补齐更长区间，例如 `2010-01-01` 至当前日期。

命令行方式：

```bash
.venv/bin/python scripts/sync_data.py --start 20100101 --end 20260517 --module all
```

可选模块：

```bash
.venv/bin/python scripts/sync_data.py --start 20100101 --end 20260517 --module basic
.venv/bin/python scripts/sync_data.py --start 20100101 --end 20260517 --module calendar
.venv/bin/python scripts/sync_data.py --start 20100101 --end 20260517 --module daily
.venv/bin/python scripts/sync_data.py --start 20100101 --end 20260517 --module financial_core
.venv/bin/python scripts/sync_data.py --start 20100101 --end 20260517 --module financial_extra
```

模块含义：

- `basic`：股票基础信息。
- `calendar`：交易日历。
- `daily`：日线、复权因子、涨跌停、每日指标，并自动聚合周线和月线。
- `financial_core`：财务指标和利润表。
- `financial_extra`：资产负债表和现金流量表。
- `all`：基础信息、交易日历、日线、每日指标和完整财务表。

查看本地数据进度与缺口：

```bash
.venv/bin/python scripts/check_sync_status.py --start 20100101 --end 20260517
```

该命令会输出总体判断、回测必需数据、可选财务表、覆盖率摘要、缺失开市日、疑似不完整日期和按年下载状态。

## 数据表

DuckDB 中主要表如下：

- `stock_basic`：股票基础信息。
- `trade_cal`：交易日历。
- `prices`：日线行情，合并了复权因子和涨跌停价。
- `weekly_prices`：由日线聚合生成的周线。
- `monthly_prices`：由日线聚合生成的月线。
- `daily_basic`：每日估值、市值、换手等指标。
- `fina_indicator`：财务指标。
- `income`：利润表。
- `balancesheet`：资产负债表。
- `cashflow`：现金流量表。
- `index_prices`：基准指数行情。
- `update_log`：同步写入日志。
- `sync_progress`：同步进度、成功、失败和缺口记录。

## 回测参数和筛选规则

基础股票池默认排除：

- 本地无行情数据的股票。
- 非正常上市状态股票。
- 北交所股票。
- ST、*ST 或退市相关股票。
- 买入期开始日前上市不足 250 天的股票。

价格信号：

- 观察期使用前复权收盘价寻找最高点。
- 买入期内，日内最低价触及 `观察期最高收盘价 * x%` 时生成信号。
- 每只股票只取买入期内首次触发信号。
- 买入价为开盘价和触发价中的较低者。
- 若触发价接近跌停价，视为不可成交。

流动性：

- 默认使用信号日前近 60 日平均成交额。
- 页面默认阈值为 3000 万元。

财务质量：

- 页面中的每个质量成长条件都可单独勾选；勾选后运行时纳入筛选，取消勾选后跳过该条件。
- 默认要求信号日前已有公告财务数据。
- 默认最低 ROE 为 5%。
- 默认最低营收同比为 -20%。
- 默认最低利润同比为 -30%。
- 默认最低现金流/利润为 -0.3。
- 默认最高资产负债率为 80%，金融行业会跳过该项约束。
- 默认剔除亏损公司，优先用归母净利润，缺失时用 EPS 兜底。
- 同时计算盈利能力、成长、估值和综合质量得分，用于排序和分析。

交易规则：

- 主板和创业板默认买入 100 股。
- 科创板默认买入 200 股。
- 卖出从信号日之后开始模拟，即近似 T+1。
- 触发止盈价为 `买入价 * (1 + y1%)`。
- 若启用止损，触发止损价为 `买入价 * (1 - y2%)`。
- 未触发止盈或止损时，在交易截止日按收盘价盯市。
- 交易成本包含佣金、最低佣金、印花税、过户费和滑点。

## 页面结果

回测完成后页面会展示：

- 核心指标：总净收益、最大资金占用、最大资金收益率、账户年化收益率、交易数、费用、胜率、盈亏比等。
- 信号漏斗：各阶段剩余数量、淘汰数量和阶段通过率。
- 剔除日志：股票在基础股票池或质量筛选中的首个失败原因。
- 基准对比：策略区间收益、年化收益、超额收益和是否跑赢。
- 策略拆解：四层策略结果对比。
- 交易明细：买入、卖出、费用、收益、持有天数、质量指标等字段。
- 复盘分析：行业统计、典型赢家、典型输家。
- 导出：交易明细 CSV 和 Excel 报告。

回测模式：

- `单次回测`：按左侧当前参数运行一组完整策略，可选策略拆解。
- `参数批量对比`：左侧基础参数作为默认值，批量输入框中填写的参数做组合回测。
- `自动寻优`：使用核心参数网格运行多组组合，输出按年化收益和最大资金收益排序的结果。

批量参数输入规则：

- 数值列表使用逗号分隔，例如 `30,40,50,60`。
- 止损列表可以使用 `无` 表示不启用止损。
- 流动性阈值输入单位为万元。
- 日期方案每行一组：`观察开始,观察结束,买入开始,买入结束,交易截止`。
- 单次最多运行 200 组组合，超过后需要缩小范围。

## 测试

运行全部测试：

```bash
.venv/bin/python -m pytest
```

也可以使用 unittest：

```bash
.venv/bin/python -m unittest discover -s tests
```

当前测试重点覆盖：

- 单次策略能跑通。
- 参数文本解析、日期方案解析、组合上限和寻优排序。
- 止盈、止损、未平仓盯市和 T+1 规则。
- 财务数据不会使用信号日之后才公告的未来数据。
- 质量筛选只记录首个失败原因。
- 亏损公司筛选优先使用归母净利润，并能用 EPS 兜底。
- 基础股票池剔除原因。
- 策略拆解四层结果。
- DuckDB upsert、自动加列、类型扩展和覆盖率报告。
- Tushare 同步重试、跳过已完成项、补缺口和失败记录。
- Excel 报告包含基准对比工作表。
- 同步进度和剩余时间估算。

## 开发提示

- `strategy_tool/backtest.py` 是策略规则最集中的文件，改筛选逻辑或交易规则时优先从这里看。
- `strategy_tool/storage.py` 负责本地 DuckDB 的读写、状态检查和周线/月线聚合。
- `strategy_tool/tushare_client.py` 负责外部数据拉取、重试、限速等待和断点续传。
- `app.py` 负责页面编排，尽量把业务逻辑留在 `strategy_tool/` 中。
- 修改同步逻辑后建议同时运行 `tests/test_tushare_client.py` 和 `tests/test_storage.py`。
- 修改回测规则后建议同时运行 `tests/test_backtest.py`。

## 注意事项

- 本工具是研究和复盘工具，不构成投资建议。
- Tushare 接口可能受账号权限、频率限制和网络状态影响，长区间同步建议分批执行。
- 长时间同步时可以重复运行同一命令，程序会尽量跳过已经完整的数据。
- 当前目录中已有本地 DuckDB 数据库，但 README 不记录 token、账户权限或任何本地密钥内容。

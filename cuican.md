# GX 项目行为规范

## 语言
- 所有回答均使用中文。

## 分支管理
- 禁止直接修改、提交、合并、重置、cherry-pick、push、或移动 main 分支。
- 禁止任何可能影响 main 分支的 Git 操作（包括 fast-forward merge、rebase 到 main、force push 等）。
- 所有工作必须在 `cuican/` 开头的独立分支上进行，创建 worktree 也必须基于非 main 分支。
- 不要在 main 分支上执行任何操作，包括 checkout、pull、fetch、stash 等。
- 不要回滚或覆盖已有的未提交改动。
- 每次开始工作前先查看 git status 和当前分支。
- 如果不确定当前分支是否为 main，先检查再操作。

## 编码规范
- 只按需求修改指定文件，保持改动最小。
- 不要顺手重构无关代码。
- 改完后做必要自检，并明确报告：改了哪些文件、分支名是什么、是否有风险。

---

# 项目速览

A股质量成长回撤策略工具。Streamlit UI + DuckDB 本地数仓 + Tushare 数据源。

## 目录结构

```
├── app.py                      # Streamlit UI 入口（回测/数据管理/设置 三页）
├── strategy_tool/
│   ├── backtest.py             # 策略规则、信号筛选、交易模拟、策略拆解
│   ├── storage.py              # DuckDB 读写、建表、覆盖率、状态报告
│   ├── tushare_client.py       # Tushare 数据拉取、重试、断点续传
│   ├── models.py               # BacktestParams / CostModel / QualityThresholds 等结构
│   ├── parameter_sweep.py      # 参数批量对比、网格寻优
│   ├── exports.py              # CSV/Excel 报告导出（含 openpyxl 图表）
│   ├── calculations.py         # 年化收益等计算
│   ├── config.py               # token 管理、暂停标记
│   ├── display.py              # 中文列名映射、展示工具
│   └── sync_progress.py        # 同步进度估算
├── tests/                      # pytest（backtest/storage/tushare/exports/sweep/sync）
├── scripts/                    # dev_app.sh、sync_data.py、check_sync_status.py
├── data/                       # 本地 DuckDB，gitignore
└── .local/                     # config.json、同步标记，gitignore
```

## 关键约定
- 本地数据库在 `data/a_share_strategy.duckdb`
- 虚拟环境在 `.venv/`，启动命令 `.venv/bin/streamlit run app.py`
- UI 页面：回测页 / 数据管理页 / 设置页
- 改回测规则 → 关注 `strategy_tool/backtest.py`，同时跑 `tests/test_backtest.py`
- 改数据库 → 关注 `strategy_tool/storage.py`，同时跑 `tests/test_storage.py`
- 本机代理始终开启，访问外网可用

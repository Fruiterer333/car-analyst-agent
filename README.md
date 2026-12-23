# car-analyst-agent

面向**车辆拍卖领域**的数据分析工作台：将自然语言问题转换为可追踪的只读查询，主动澄清歧义，并用固定评测集比较不同配置的分析质量。

公开仓库仅包含代码、评测逻辑和数据生成脚本；不分发原始 CSV、DuckDB 文件或运行归档。数据时间范围以数据库元数据为准，不能把成交记录覆盖的空缺当作市场需求变化。

## 亮点

- LangGraph 流程：`clarify → plan → execute → self_check → answer`。
- 只读 DuckDB、YAML 语义层和 SQL/Python/图表工具，所有工具调用均可追踪。
- 支持 v1 单表与 v2 多表数据集；服务默认使用 v1，工作台可按请求选择数据集。
- 支持显式引用同一会话中的上一轮分析，复用可核实的时间与标准指标条件。
- 离线演示不调用模型；真实模式由服务端环境变量提供模型密钥。

## 架构

```mermaid
flowchart LR
  UI[React 工作台 / 评测看板] --> API[FastAPI + SQLite 历史]
  API --> C[歧义澄清]
  C --> P[规划]
  P --> E[执行]
  E --> S[自校验]
  S --> A[回答与证据]
  S --> E
  P --> SEM[语义层：指标 / 维度 / 时间口径]
  E --> TOOLS[工具层：SQL / Python / 图表]
  SEM --> TOOLS
  TOOLS --> DB[(只读 DuckDB)]
  A --> EV[固定评测集与程序判分]
  EV --> J[L3 Judge：引用核验与审计]
  EV --> UI
  J --> UI
```

工具定义集中在 `tools/schemas.py`，支持 `mcp`（stdio）和 `inprocess` 两种后端。批量评测与 Web 演示默认使用 `inprocess`；Agent CLI 和 Web 端可切换到 `mcp`。

## v2 数据集

Dataset v2 是车辆拍卖领域的多表业务库：**9 张表、2,664,444 行**。其中业务表覆盖车辆、上拍、检测、成交以及品牌、卖方、地区、车身类型等维表，另有 `meta` 元数据表。生成脚本为 `data/build_db.py` 和 `data/v2/generate.py`。

v2 评测集共 **148 题**：L1 30、L2 56、SYN 36、AMB 14、L3 12；`split:tune` 74 题、`split:holdout` 74 题。离线门禁包含 **16 个 G-trap** 与 **122 个 G-oracle**。流程字段（流拍、撤拍、待定、检测、佣金和退车等）中的合成部分是可调假设，不代表真实市场统计。

主要时间口径分别使用 `auction_date`、`deal_date` 和 `inspected_at`。默认成交类指标只统计 `deals.status = 'completed'`；检测关联使用 `inspection_id`，避免按 VIN 连接造成扇出。完整表结构、连接边界和确定性规则见 [`docs/v2_dataset.md`](docs/v2_dataset.md)。

## 正式评测结果

以下为优化后版本的独立验收结果，与优化前的基线版本对照。两组均为 148 题 × 3 轮 = 444 题次，配置为 `deepseek/full`、Judge `qwen4`、契约 `v1.32`。

| 指标 | 基线版本（优化前） | 优化后版本 | 变化 |
|---|---:|---:|---:|
| 总体逐次通过率 | 60.14%（267/444） | **82.21%（365/444）**，95% Wilson CI 78.38–85.48% | **+22.07 pp** |
| 多数投票（≥2/3） | 58.78%（87/148） | **82.43%（122/148）** | **+23.65 pp** |
| 误澄清（3 轮合计） | 127（31.59%） | **8（1.99%）** | `clarify_recall` 保持 100% |
| Judge 失败 | — | **0/36** | — |
| 平均耗时 | — | **8.71s** | — |
| 稳定性 | — | **87.16%** | — |
| SYN 口径一致率 | — | **55.56%**（多数 58.33%） | — |

五档结果（逐次 / 多数）：L1 **97.78% / 100.00%（30/30）**；L2 **74.40% / 75.00%（42/56）**；SYN **77.78% / 77.78%（28/36）**；AMB **100.00% / 100.00%（14/14）**；L3 **72.22% / 66.67%（8/12）**。

泛化性验证：`split:tune`（74 题）为 **60.81% → 86.49%**（+25.68 pp，多数 65/74）；未见过的 `split:holdout`（74 题）为 **59.46% → 77.93%**（+18.47 pp，多数 57/74）。

账本按未缓存峰价估算 **¥76.57**（Agent ¥74.09 + Judge ¥2.48），不是平台实际账单。旧实验或单轮数字不替代上述正式 ×3 结果。

## 追问能力

显式引用上下文机制已经实现，代码位于 `agent/followup.py`。不引用来源时，每个问题独立分析；显式引用时，只复用同一会话、同一数据集、已完成且可核实的时间和标准指标条件。车型、地区等对象筛选不会静默继承，当前问题必须明确写出；无法核实的条件会进入审计字段并触发既有澄清规则。

C3 v2 追问实测目前为 **19/50**（reference 17/24，control 2/26，`source_unverified=0`），尚未完全通过。剩余失败集中在 SQL 形状、时间核验与区间标注，不能把该实测结果写成已通过门槛。

## 快速开始

需要 Docker Desktop / Docker Compose，并先准备本地 v1 数据库：

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m data.build_db \
  --input data/raw/car_prices.csv \
  --db data/car_sales.duckdb
docker compose up --build -d
```

打开 <http://localhost:8080>。默认 `DEMO_MODE=offline`，不调用模型；离线模式只用于展示工具链与固定澄清流程，不代表真实模型能力。

生成 v2 多表库：

```sh
python -m data.v2.generate \
  --v1-db data/car_sales.duckdb \
  --out data/car_auction_v2.duckdb
```

将 v2 库以只读方式挂载到 `/app/data/car_auction_v2.duckdb`，并设置 `DATASET=v2`。未挂载时仍可运行默认的 v1 离线演示。

真实模式需要在服务端环境中设置密钥并承担相应费用：

```sh
read -rs DEEPSEEK_API_KEY
export DEEPSEEK_API_KEY
DEMO_MODE=live docker compose up --build -d
```

运行结束后可使用 `env -u DEEPSEEK_API_KEY -u DASHSCOPE_API_KEY DEMO_MODE=offline docker compose up -d` 切回离线演示。

## 评测与复现

评测集按题目和配置生成 manifest，记录提交、题库哈希、模型、Judge、重复次数、成本和结果。新实验应使用新的 run 名，不续跑不同题库或不同配置的旧身份。

```sh
.venv/bin/python -m evals.run \
  --tasks evals/tasks \
  --models deepseek \
  --configs full \
  --repeats 3 \
  --judge-model qwen4 \
  --name my_new_evaluation
.venv/bin/python -m evals.report runs/eval/my_new_evaluation
```

评测归档导入脚本只读来源并拒绝覆盖不同内容。看板成本是 Agent token 估算，不包含未知 Judge 用量预留，不能直接等同于平台账单。离线测试不调用真实模型。

## 目录

- `agent/`：澄清、规划、执行、自校验、回答与追问上下文。
- `dataset/`、`semantic/`、`semantic_v2/`、`tools/`：数据集 profile、语义口径和工具层。
- `data/`：v1 数据库构建、v2 生成器与规则。
- `evals/`：题库、参考答案、程序判分、Judge 与报告生成。
- `tests/`：离线单元测试、v2 门禁和追问验收夹具。
- `server/`、`web/`：FastAPI 后端与 React 工作台。
- `scripts/`、`docker/`、`docs/`：归档导入、容器交付和技术契约。

## 数据与许可

公开仓库仅含代码与数据生成脚本，不分发原始 `car_prices.csv` 或任何 DuckDB 文件。用户应自行取得有权使用的数据副本并在本地构建数据库。

本地参考 CSV 的大小为 **88,047,552 字节**，与 Kaggle `syedanwarafridi/vehicle-sales-data` 页面（页面标注 MIT）的文件大小一致；实际下载来源尚未独立核实，因此该匹配不构成来源证明。

仓库代码采用 **MIT License**，详见 [`LICENSE`](LICENSE)。数据文件的许可与代码许可相互独立，使用者应遵守实际数据来源页面的条款。

## 局限

- 单一车辆拍卖数据集不能代表全部市场；时间覆盖不均时，空缺不应解释为需求变化。
- Judge 的引用核验只能证明回答是否提供了对应出处，不能替代 SQL 结果核实；开放分析题仍有主观误差。
- `agent/checks.py` 的合计金额豁免在结果表读取后，尚未覆盖所有非 DataFrame 边界。
- 按值匹配豁免来源时，当前逻辑尚未区分行维度；同值跨行时只能作为有限的来源证据。
- Python 工具使用子进程、超时和网络补丁，但**不是操作系统级安全沙箱**，只适合可信代码与受控本地环境。
- 本项目不包含认证、多人隔离或公开部署所需的完整安全控制。

更多契约细节见 [`docs/contract.md`](docs/contract.md)，数据集边界见 [`docs/v2_dataset.md`](docs/v2_dataset.md)，交付边界见 [`docs/delivery.md`](docs/delivery.md)。

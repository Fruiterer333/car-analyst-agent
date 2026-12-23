# 接口契约 v1.32（C3 显式追问）

> v1.32（C3 第二轮）：显式点名新指标且成功 SQL 含该指标时优先记 overridden，辅助样本量不再误记沿用来源指标；无引用路径与日期判定不变。

> v1.31（C3 第一阶段）：新增显式来源引用、冻结条件快照与确定性沿用审计；仅继承可核实时间和标准指标。无引用路径保持 v1.30 行为。正式验收在单独的发布流程中进行。

> v1.30（2026-12-01，STRATEGY-01第0部分）：VERIFY-18完成L3×3，默认18的奇数多数作答4/10，未达≥6/10，未保住上限30的7/10；采用已验证的工具上限30。原p90规则仅纳入已作答运行，并忽略按题多数放大截断的影响。只调整execute工具默认上限；LLM上限20、时间120秒及prompt、Judge、题库不变。该前置提交可独立审查，策略修改另行冻结和回归。

> v1.29（CLOSE-01）：Web 应用启动时校验 `TOOL_BACKEND`，允许 `inprocess`（默认）或 `mcp`（7.3 节）；评测报告增加 L3 全局检查审计汇总（6.6 节）。CLI、批量评测工具后端、Agent 默认预算和判分逻辑不变。

> v1.28（2026-11-30）：依据BUDGET-02上限30的L3×3校准结果，execute工具调用默认上限由15改为18。全20题多数作答9→14、奇数10题4→7；多数通过4→6/20、奇数2→3/10。作答运行p90按最近秩为18（线性插值17.5向上取整同为18）。18未单独验证，不能宣称完整保留上限30的效果。v2回归中明确题（L1、L2、SYN）从未撞到15次上限，提高上限不改变这些既有轨迹，按既定方案不重跑全量真实回归；离线全量仍须通过。LLM调用和时间预算、Agent流程、prompt、Judge与题库不变。

> v1.27 勘误（LIVE-02）：4.2 明确 Python 子进程启动/异常退出使用既有 internal 类型及脱敏诊断；不增改字段、错误枚举或评测版本。

> v1.27：B5第一部分新增关闭推理的deepseek-v4-pro注册项与人民币价格口径；开推理接入取消；Agent/Judge提示词、流程、默认预算和题库不变。

> v1.26：JUDGE-01 增加 must_mention 原文引用核验、criteria 引用审计和全局违规检查。第二阶段约定：全局检查和criteria引用失败仅审计，选定qwen4-max关闭思考。

> v1.25：B3 AGENT-V2 / PLAN-01 接收端截断超长 lookup_terms 并记录原始数量；CLARIFY-01 校准澄清提示词，并追加 clarification 审计字段（5.4、6.4 节）。依据：B3 任务说明及 2026-11-27 审计补充；两题已人工 verified；正式回归已完成，四项硬门槛通过，L3作答率目标未达，2026-11-27 独立审查 CONDITIONAL PASS，随后合入。
>
> v1.24：DEMO-01 M1 根据冻结设计增加 Web 层依赖和接口。
>
> v1.23：MISC-01 为 Agent 模型请求及评测层退避规定 1 秒最短剩余预算（5.4 节、评测层网络重试条文）。

> v1.22：GRADER-B 修订 ranked_list 名称匹配的数字边界、日期语境、“11 年以上”写法及中文兜底词（6.2 节）。

> v1.21：FIX-02（BUDGET-01 / DEP-01，含 M1 修订）：评测层重试受 Agent 时间预算约束；明确 SDK 与 Judge 重试层次、请求超时限制及可选错误分类字段。
> v1.20：scores 增加 match_transform，记录判对时的数值换算方式（6.4 节）。
> v1.19：新增 composite 参考答案类型；ranked_list 别名可由参考 SQL 生成；abs_tolerance；百分数与小数双向换算；share_of_deals 分组时排除空值（3.1、6.2 节）。
> v1.18：values 一一匹配；ranked_list 英文按整词匹配；Judge 失败的记法；失败预标只针对答错的运行；口径一致率只比较主答案；续跑规则（6.2、6.4、6.7、6.8 节）。
> v1.17：scores 中 rubric 结果的结构；Judge 模型的指定规则（6.4、6.7 节）。
> v1.16：Answer 增加 key_numbers；注册表增加缓存命中价格；rubric 通过条件包含 must_mention / must_not（5.1、5.2、6.2 节）。
> v1.15：value / values 类型增加可选字段 `compare_abs`（6.2 节）。
> v1.14：新增列说明文件 `semantic/columns.yaml`（3.5 节）；describe_schema 的说明来源改为它，并隐藏溯源列（4.1 节）。
> v1.13：第 6 节评测部分完整定义：题目格式、参考答案类型、轨迹约束、运行记录、评测配置、指标。
> v1.12：max_tool_calls 只限制 execute 阶段；Langfuse 认 LANGFUSE_BASE_URL；注册表增加 price_currency、extra_body；草稿数字规则；澄清节点的数据背景自动生成（5.1、5.4 节）。
> v1.11：Budget 增加 input_tokens / output_tokens；AgentResult 增加 trace_id；Langfuse 接入方式（5.2、5.3、5.4 节）。
> v1.10：LLM 超时与重试参数；无取数时 traceability 判 fail；超时后保留已得草稿；规划节点生成查询词（5.1、5.4 节）。
> v1.9：StepResult 增加 phase；run_agent 增加 tool_schemas 参数；允许内部状态字段；明确中止时的回答与置信度、预算计数规则（5.2、5.3 节）。
> v1.8：run_sql 安全收紧与结果存储上限；Series 结果的处理；调用日志增加 error_detail（4.1、4.3 节）。
> v1.7：补全 ToolClient 的构造参数、允许列表行为、tool_schemas() 格式（OpenAI function calling）和 MCP server 命令行参数（4.4 节）。
> v1.6：模型改为通过 `config/models.yaml` 注册表按名字选择，支持多家模型对比（5.1 节）。
> v1.5：seller_type 增加 `manufacturer`（厂商及其再营销部门）；meta.source_file 只记文件名。
> v1.4：修正稀疏区间规则（3.4 节）；卖方分类规则支持多词关键词，金融类优先（2.3 节）。
> v1.3：细化第 4、5 节（工具输入输出、错误类型、结果存储、ToolClient、AgentConfig 与状态模型），新增 describe_schema 工具，`runs/` 目录。
> v1.2：region 增加 `territory`（美国属地，如波多黎各 pr）。
> v1.1：补充占比类指标的分母规则（3.1 节）、seller_name 并列规则和 lt 关键词说明（2.1、2.3 节）。

> 本文件是各模块共用的接口与行为约定，路径为 `docs/contract.md`。
> 契约要改：先改这里（版本号 +1），再改代码。超时等数字是初始值，可以调。
> 本文件取代 `03_项目规格.md` 中「数据设计」的表结构和「接口契约」一节。

## 1. 仓库结构

```
car-analyst-agent/
├── data/
│   ├── raw/              # 原始 car_prices.csv（不提交）
│   ├── rules/            # 清洗与标注规则 CSV（提交）
│   ├── build_db.py       # 构建 DuckDB
│   └── car_sales.duckdb  # 构建产物（不提交）
├── semantic/             # metrics.yaml 语义层及加载、时间口径解析
├── tools/                # MCP server：四个工具 + harness 策略
├── agent/                # LangGraph 状态图与节点
├── evals/                # 评测集、参考 SQL、判分器、报告
├── docs/contract.md      # 本文件
├── reports/              # 生成的报告（不提交）
├── runs/                 # 工具结果、图片、调用日志（不提交）
├── tests/
└── README.md
```

## 2. 数据库（DuckDB，文件 `data/car_sales.duckdb`）

### 2.1 表

```sql
-- 成交记录，一行一笔成交
sales(
  sale_id        INTEGER PRIMARY KEY,  -- 清洗后按原文件顺序编号，从 1 开始
  vin            VARCHAR,              -- 同一辆车可能多次成交，不去重
  year           INTEGER,              -- 年款
  car_age        INTEGER,              -- max(0, 成交年份 - year)
  make           VARCHAR,              -- FK → makes.make，规范名，如 'Toyota'
  model          VARCHAR,              -- 规范写法（同一车型取出现最多的写法）
  trim           VARCHAR,              -- 规范写法，规则同 model
  body_raw       VARCHAR,              -- 原始车身，转小写
  body_type      VARCHAR,              -- FK → body_types.body_type，可为 NULL
  transmission   VARCHAR,              -- 'automatic' | 'manual' | NULL
  state          VARCHAR,              -- FK → regions.state，小写代码，如 'fl'
  condition      DOUBLE,               -- 统一后的 10–50 分制车况评分
  condition_raw  DOUBLE,               -- 原始值
  odometer       DOUBLE,               -- 英里；999999 或 ≤0 记为 NULL
  color          VARCHAR,              -- 小写；'—' 记为 NULL
  interior       VARCHAR,              -- 同上
  seller_id      INTEGER,              -- FK → sellers.seller_id
  mmr            DOUBLE,               -- 市场估值，美元
  selling_price  DOUBLE,               -- 成交价，美元
  sale_date      DATE
)

makes(make PRIMARY KEY, make_cn, make_tier, origin)
  -- make_tier: 'luxury' | 'mainstream' | 'other'（非乘用车品牌）
  -- origin:    'us' | 'japan' | 'korea' | 'germany' | 'uk' | 'sweden' | 'italy' | 'other'

sellers(seller_id PRIMARY KEY, seller_name, seller_key, seller_type, deal_count)
  -- seller_key:  归并键（小写、非字母数字转空格、合并空格）
  -- seller_name: 该归并键下出现最多的原始写法；并列时取字典序最小的写法
  -- seller_type: 'rental' | 'finance' | 'manufacturer' | 'fleet' | 'dealer' | 'other'
  --   匹配顺序：finance → manufacturer → rental → fleet → dealer，都不命中为 other
  -- seller_id:   按 deal_count 降序、seller_key 升序编号，保证可复现

regions(state PRIMARY KEY, state_cn, region, region_cn, country)
  -- region: 美国按人口普查局四大区 'northeast' | 'midwest' | 'south' | 'west'；
  --         美国属地（如 pr 波多黎各）为 'territory'（region_cn '美国属地'，country 'US'）；
  --         加拿大省份统一为 'canada'
  -- country: 'US' | 'CA'

body_types(body_type PRIMARY KEY, body_type_cn)
  -- 'Sedan' 轿车 | 'SUV' SUV | 'Pickup' 皮卡 | 'Minivan' MPV | 'Van' 厢式车 |
  -- 'Coupe' 轿跑 | 'Convertible' 敞篷车 | 'Hatchback' 两厢车 | 'Wagon' 旅行车

meta(key PRIMARY KEY, value VARCHAR)
  -- 至少包含：data_min_date、data_max_date（即 T）、sparse_periods（JSON 列表）、
  --          row_count、source_file（只记文件名，不含本机路径）
```

### 2.2 视图（agent 默认查询入口）

```sql
CREATE VIEW sales_enriched AS
SELECT s.*,
       m.make_cn, m.make_tier, m.origin,
       se.seller_name, se.seller_type,
       r.state_cn, r.region, r.region_cn, r.country,
       b.body_type_cn,
       CAST(DATE_TRUNC('month', s.sale_date) AS DATE)    AS sale_month,
       -- 例：'2015Q1'
       CAST(YEAR(s.sale_date) AS VARCHAR) || 'Q' || CAST(QUARTER(s.sale_date) AS VARCHAR) AS sale_quarter,
       CASE WHEN s.car_age <= 3 THEN '0-3'
            WHEN s.car_age <= 6 THEN '4-6'
            WHEN s.car_age <= 10 THEN '7-10'
            ELSE '11+' END                                AS car_age_bucket,
       CASE WHEN s.mmr > 0 THEN s.selling_price / s.mmr END AS premium_ratio
FROM sales s
LEFT JOIN makes m       ON s.make = m.make
LEFT JOIN sellers se    ON s.seller_id = se.seller_id
LEFT JOIN regions r     ON s.state = r.state
LEFT JOIN body_types b  ON s.body_type = b.body_type;
```

### 2.3 规则文件（`data/rules/`，提交到仓库）

| 文件 | 列 | 作用 |
|---|---|---|
| `make_aliases.csv` | alias, make | 小写原始品牌 → 规范名（覆盖全部取值，含 `vw`、`mercedes-b`、`chev truck` 等） |
| `makes.csv` | make, make_cn, make_tier, origin | makes 表内容 |
| `body_types.csv` | body_raw, body_type | 小写原始车身 → 九大类；无法归类的映射为空 |
| `body_type_names.csv` | body_type, body_type_cn | body_types 表内容 |
| `seller_type_rules.csv` | priority, keyword, seller_type | 按 priority 从小到大，对 seller_key 做整词匹配（多词关键词按整词短语匹配，如 `wells fargo`），首个命中生效；都不命中为 other。priority 顺序为 finance → manufacturer → rental → fleet → dealer。没有末尾匹配等特殊逻辑，`lt` 也按普通整词处理 |
| `regions.csv` | state, state_cn, region, region_cn, country | regions 表内容 |

## 3. 语义层（`semantic/metrics.yaml`）

三部分：`metrics`、`dimensions`、`time_ranges`。

### 3.1 指标

所有 `sql` 都是作用于 `sales_enriched` 的聚合表达式。字段：`name`、`label`、`synonyms`、`sql`、`unit`、`default_time_range`、`requires_group_by`（默认 false）、`notes`。

| name | label | sql | unit |
|---|---|---|---|
| deal_count | 成交量 | `COUNT(*)` | count |
| avg_deal_price | 平均成交价 | `AVG(selling_price)` | USD |
| median_deal_price | 成交价中位数 | `MEDIAN(selling_price)` | USD |
| avg_mmr | 平均市场估值 | `AVG(mmr)` | USD |
| avg_odometer | 平均里程 | `AVG(odometer)` | miles |
| avg_condition | 平均车况评分 | `AVG(condition)` | score |
| avg_car_age | 平均车龄 | `AVG(car_age)` | years |
| premium_rate | 平均溢价率 | `AVG(premium_ratio) - 1` | ratio |
| premium_share | 溢价成交占比 | `AVG(CASE WHEN premium_ratio IS NULL THEN NULL WHEN premium_ratio > 1 THEN 1.0 ELSE 0.0 END)` | ratio |
| discount_share | 低于估值成交占比 | `AVG(CASE WHEN premium_ratio IS NULL THEN NULL WHEN premium_ratio < 1 THEN 1.0 ELSE 0.0 END)` | ratio |
| share_of_deals | 成交占比 | `COUNT(*) * 1.0 / SUM(COUNT(*)) OVER ()` | ratio |

- 全部指标 `default_time_range: all`：问题未提时间时用全量数据，并在回答里写明口径。
- `premium_rate` 的含义：0.02 表示平均比市场估值高 2%。
- **占比类分母规则**：凡是「满足条件的行数 / 总行数」类的占比，分母排除被判断字段为 NULL 的行。例：「车况低于 20 分的占比」= condition < 20 的行数 / condition 非空的行数。`premium_share`、`discount_share` 已按此规则排除 mmr 缺失的行。
- `share_of_deals` 的 `requires_group_by: true`；按时间对比占比时，需要在 `OVER` 里按时间分区；**按某个维度分组计算占比时，先用 WHERE 排除该维度为空的行**，与占比分母规则一致（都写进 notes）。
- 同义词示例：成交量 →「卖了几辆」「成交多少台」；平均成交价 →「均价」「一般卖多少钱」；溢价成交占比 →「溢价卖出的比例」「卖得比 MMR 高的占比」。**不同指标之间的同义词不能重复。**

### 3.2 维度

字段：`name`、`label`、`synonyms`、`column`、`notes`。至少包含：

`make`（品牌）、`model`（车型）、`body_type`（车身类型）、`transmission`（变速箱）、`state`（州）、`region`（大区）、`make_tier`（品牌档次）、`origin`（产地系别）、`seller_type`（卖方类型）、`car_age`（车龄）、`car_age_bucket`（车龄段）、`sale_month`（成交月份）、`sale_quarter`（成交季度）。

中文实体：品牌、州、车身类型的中文名分别在 `make_cn`、`state_cn`、`body_type_cn` 列中。车型不提供中文名，由模型自行对应（例如「凯美瑞」→ Camry）。

### 3.3 时间口径

T = `meta.data_max_date`（最大有效成交日期）。所有区间都包含两端。

| name | label | 定义 |
|---|---|---|
| all | 全部数据 | `[data_min_date, T]` |
| last_30_days | 最近 30 天 | `[T−29 天, T]` |
| last_90_days | 最近 90 天 | `[T−89 天, T]` |
| last_quarter | 上个季度 | 季度结束日 ≤ T 的最近一个完整季度 |
| quarter_to_date | 本季度至今 | `[T 所在季度第一天, T]` |

`semantic/time_ranges.py` 提供 `resolve_time_range(name: str, meta: dict) -> tuple[date, date]`，所有模块统一调用它，不各自计算。

### 3.4 数据覆盖提示

`meta.sparse_periods` 是 JSON 列表，例如 `[{"start": "2015-03-16", "end": "2015-05-17"}]`。计算规则：在 `[data_min_date, T]` 内按周（周一至周日）计数，**包括 0 行的周**；阈值 = 全部周行数的 90 分位数 × 10%；行数低于阈值的周记为稀疏，相邻稀疏周合并，区间端点截断到 `[data_min_date, T]` 之内。（v1.3 用「非空周中位数 × 5%」，因稀疏周本身较多，中位数被拉低，漏掉了 2015-03 至 05 的空洞，已废弃。）

### 3.5 列说明（`semantic/columns.yaml`）

为 `sales_enriched` 的**每一列**提供说明，相当于数据库的字段注释：

```yaml
columns:
  - name: condition
    description: 车况评分，已统一为 10–50 分，越高越好；约 1.2 万行为空
  - name: condition_raw
    description: 原始车况评分（两种量表混用），仅用于溯源
    hidden: true
  - name: body_type
    description: 车身大类
    values: {Sedan: 轿车, SUV: SUV, Pickup: 皮卡, Minivan: MPV, Van: 厢式车, Coupe: 轿跑, Convertible: 敞篷车, Hatchback: 两厢车, Wagon: 旅行车}
```

- 每一列都必须有非空的 description；取值少于约 15 个的类别列写出 `values`（取值 → 中文名）。
- 溯源列 `condition_raw`、`body_raw`、`seller_id` 标为 `hidden: true`：describe_schema 不返回，但 SQL 仍可查询。
- **列说明不属于语义层开关的控制范围**：semantic_layer 为 False 时 describe_schema 照常返回这些说明。语义层开关只控制 metrics_lookup（指标、维度同义词、时间口径）。

## 4. 工具（MCP）

### 4.1 工具清单

五个工具，分四类：语义层（metrics_lookup、describe_schema）、取数（run_sql）、计算（run_python）、画图（make_chart）。

| 工具 | 输入 | 成功时的输出字段 | Harness 约束 |
|---|---|---|---|
| metrics_lookup | `query: str`，`top_k: int = 5` | `matches`、`data_context` | 无 |
| describe_schema | 无 | `view`、`columns` | 无 |
| run_sql | `sql: str`，`max_rows: int = 50`（上限 200） | `result_ref`、`columns`、`row_count`、`preview`、`truncated`、`storage_capped`、`elapsed_s` | 只读；单条 SELECT / WITH；禁止外部访问；超时 10 秒；最多保存 10 万行 |
| run_python | `code: str`，`inputs: list[str] = []`（result_ref 列表） | `stdout`、`result_ref`（可为 null）、`result_preview`、`elapsed_s` | 子进程运行；禁用网络；超时 30 秒；stdout 最多 10000 字符 |
| make_chart | `result_ref: str`，`chart_spec: dict` | `chart_path` | 无 |

字段细节：

- `metrics_lookup.matches`：列表，每项 `{kind, name, label, score, definition}`。`kind` 为 `metric` | `dimension` | `time_range`；`definition` 是该项在 metrics.yaml 中的全部字段；`time_range` 类还附带 `start`、`end`（已按 3.3 节解析成具体日期）。`query` 为 `"*"` 时返回全部条目。
- `metrics_lookup.data_context`：`{data_min_date, data_max_date, sparse_periods}`，来自 meta 表，每次都返回。
- `describe_schema.columns`：`sales_enriched` 中未隐藏的每一列 `{name, type, description, values}`，description 和 values 取自 `semantic/columns.yaml`（3.5 节）；`hidden: true` 的列不返回。
- `run_sql.preview` / `run_python.result_preview`：最多 `max_rows` 行，格式 `list[dict]`，值都可 JSON 序列化（日期转 `YYYY-MM-DD`）。
- `run_python`：代码运行前，每个输入 ref 都以 DataFrame 形式提供，变量名为 `df_<ref>`，同时提供字典 `inputs = {ref: DataFrame}`；代码给变量 `result` 赋值（DataFrame、Series、标量或 dict）时，保存为新的 result_ref。Series 先执行 `reset_index()` 转成 DataFrame，没有名字的值列命名为 `value`。
- `run_sql` 的安全规则：
  - 关键词检查和多语句检查都**跳过字符串字面量和带引号的标识符**（例如 `WHERE seller_name = 'car drop'` 合法）；返回 forbidden 时，message 写明命中的关键词。
  - 只读连接打开后执行：`SET enable_external_access = false`、`SET autoinstall_known_extensions = false`、`SET autoload_known_extensions = false`，最后 `SET lock_configuration = true`。`read_text`、`read_csv`、`glob` 等读取外部文件的函数因此不可用。
  - 结果最多保存 100,000 行。超出时只保存前 100,000 行，`storage_capped` 为 true，`row_count` 为实际保存的行数，并在 message 中提示应在 SQL 中先聚合。
- `make_chart.chart_spec`：`{type: "bar"|"line"|"scatter", x: 列名, y: 列名, title: str, series: 列名 | null}`。输出 PNG，中文标题和标签必须能正常显示。

### 4.2 统一返回格式

```json
{"ok": true,  "error": null, "...": "上表中的成功字段"}
{"ok": false, "error": {"type": "syntax_error", "message": "...", "retryable": true}}
```

| error.type | 含义 | retryable |
|---|---|---|
| syntax_error | SQL 或 Python 代码有错 | true |
| forbidden | 违反只读或语句限制，或调用了当前配置不允许的工具 | false |
| timeout | 超时 | true |
| not_found | result_ref、列名或指标不存在 | true |
| invalid_input | 参数格式不对（如 chart_spec 缺字段） | true |
| internal | 其他未预期错误 | false |

`run_python` 子进程非零退出或未生成结果属于 `internal`（不应通过修改分析代码重试），message 包含退出码及最多 2000 字符的 stderr 末尾；返回前屏蔽当前环境中的密钥、令牌、密码等凭据值和 Bearer 凭据。启动时先加载 SSL，再启用原有网络补丁，保证本地 Parquet 输入可读。用户代码自身抛出的异常仍为 `syntax_error`，超时仍为 `timeout`。

`retryable` 的含义是「修改参数后再试有意义」，不是「原样重试」。

### 4.3 结果存储

- `result_ref` 格式为 `r_` + 8 位十六进制，例如 `r_3f9a12bc`。
- 结果保存在 `runs/<session_id>/results/<ref>.parquet`（标量和 dict 存为 `.json`），图片保存在 `runs/<session_id>/charts/`。`runs/` 不提交。
- 每次工具调用追加一行到 `runs/<session_id>/tool_calls.jsonl`：`{ts, tool, args, ok, error_type, elapsed_s, result_ref, error_detail}`。`error_detail` 记录内部异常的类型和 traceback，只写日志，不返回给 agent。

### 4.4 Python 调用接口（T03 提供，T04 使用）

```python
ToolCaller = Callable[[str, dict], dict]   # (工具名, 参数) -> 4.2 节格式的返回值

ALL_TOOLS = ["metrics_lookup", "describe_schema", "run_sql", "run_python", "make_chart"]

class ToolClient:
    def __init__(
        self,
        db_path: str,
        session_id: str,
        backend: Literal["inprocess", "mcp"] = "inprocess",
        *,
        semantic_path: str = "semantic/metrics.yaml",
        runs_dir: str = "runs",                     # 结果写到 <runs_dir>/<session_id>/
        sql_timeout_s: float = 10.0,
        python_timeout_s: float = 30.0,
        allowed_tools: Optional[list[str]] = None,  # None 表示 ALL_TOOLS
    ): ...
    def call(self, name: str, args: dict) -> dict
    def tool_schemas(self) -> list[dict]
    def close(self) -> None                         # 关闭数据库连接；mcp 后端同时结束子进程
    # 支持 with 语句（__enter__ / __exit__ 调用 close）
```

- `call` 的行为：工具名不在 `ALL_TOOLS` 中 → `not_found`；在 `ALL_TOOLS` 中但不在 `allowed_tools` 中 → `forbidden`。
- `tool_schemas()` **只返回 `allowed_tools` 中的工具**，格式为 OpenAI function calling 格式：

```json
{"type": "function",
 "function": {"name": "run_sql",
              "description": "中文说明：做什么、什么时候用、注意事项",
              "parameters": {"type": "object", "properties": {...}, "required": [...]}}}
```

- `tools/schemas.py` 中每个工具只维护一份 `{name, description, input_schema}`：MCP 注册时把 `input_schema` 作为 `inputSchema`，`tool_schemas()` 把它包装成上面的格式作为 `parameters`。两处内容必须相同。
- MCP server 的命令行参数与构造参数一一对应：`--db`、`--session`、`--semantic`、`--runs-dir`、`--sql-timeout`、`--python-timeout`。`allowed_tools` 只在客户端检查，server 端注册全部五个工具。
- `inprocess` 直接调用工具函数，用于测试和批量评测；`mcp` 通过 stdio 启动 MCP server 再调用。两种后端对同一调用必须返回相同结果（`elapsed_s` 等耗时字段除外）。agent 只依赖 `ToolCaller` 这个函数签名，测试时可以换成假实现。

## 5. Agent

### 5.1 配置

```python
class AgentConfig(BaseModel):
    model: str                      # config/models.yaml 中的模型键名，如 "deepseek"
    semantic_layer: bool = True     # False 时不向模型提供 metrics_lookup
    clarify: bool = True            # False 时跳过澄清节点
    self_check: bool = True         # False 时跳过自校验节点
    max_tool_calls: int = 30        # 只限制 phase=execute 的调用次数
    max_llm_calls: int = 20
    max_seconds: int = 120
    max_retries_per_error: int = 2  # 同一工具连续出错的最大重试次数
    llm_timeout_s: float = 60       # 单次 LLM 请求超时；实际取 min(llm_timeout_s, 剩余时间预算)
    llm_max_retries: int = 1        # 只用于非评测路径；评测路径执行评测层重试规则
```

模型通过 OpenAI 兼容接口调用，配置放在 `config/models.yaml`（提交到仓库，不含密钥）：

```yaml
models:
  deepseek:
    base_url: <DeepSeek 的 OpenAI 兼容地址>
    model_id: <具体模型名>
    api_key_env: DEEPSEEK_API_KEY      # 密钥只从这个环境变量读取
    price_per_1m_input_tokens: null    # 联调时按官方价格页填写，用于计算成本
    price_per_1m_output_tokens: null
    price_per_1m_cache_hit_input_tokens: null  # 缓存命中的输入价格；为 null 时按普通输入价计算
    price_currency: USD                # 价格币种：USD | CNY
    extra_body: {}                     # 每次请求附带的厂商参数（如关闭思考模式）
  qwen:
    base_url: <通义千问的 OpenAI 兼容地址>
    model_id: <具体模型名>
    api_key_env: DASHSCOPE_API_KEY
    price_per_1m_input_tokens: null
    price_per_1m_output_tokens: null
```

`base_url`、`model_id` 和价格在联调时按两家的官方文档填写，开发阶段可以留占位值。Usage 需要分别记录输入和输出 token 数，用于计算成本。

### MODEL-CMP-01 注册表（v1.27）

- 依据2026-11-28范围收缩，只新增deepseek-v4-pro，thinking.type=disabled；取消flash开推理和接入层改动。Agent实现与689b051一致，关闭推理请求体兼容性由MockTransport逐字节比较验证。
- deepseek与deepseek-v4-pro使用官方人民币峰时保守价格（空闲半价）；只影响新计算，不改写历史报告USD换算口径。B5比较flash/pro关闭推理；B6限定no_semantic、no_clarify。
- Agent/Judge prompt、graph、AgentConfig默认值和题库不变。正式运行须在相关改动合入后完成变基，并以干净提交启动。

### 5.2 状态

```python
class AgentState(TypedDict):
    question: str
    clarification_answer: Optional[str]      # 用户对追问的回答（多轮时填写）
    clarification: Optional[ClarifyRequest]  # 需要追问时填写
    resolved_metrics: list[dict]             # metrics_lookup 命中的定义
    plan: list[str]                          # 子任务描述
    steps: list[StepResult]
    check: Optional[CheckResult]
    answer: Optional[Answer]
    budget: Budget
    followup_context: NotRequired[dict]  # 仅有引用时写入的冻结快照
    followup: NotRequired[dict]          # 仅有引用时写入的沿用结果
    followup_time_disabled: NotRequired[bool]  # 关闭澄清且时间冲突时停用时间继承
```

```python
class ClarifyRequest(BaseModel):
    ambiguity_type: Literal["time_range", "metric_definition", "object_scope", "other"]
    question: str                  # 给用户的追问
    options: list[str]             # 2–4 个选项

class StepResult(BaseModel):
    index: int
    phase: Literal["prepare", "execute", "check"]  # 规划前的自动查询 / 执行循环 / 自校验中的查询
    tool: str
    args: dict
    ok: bool
    error_type: Optional[str]
    result_ref: Optional[str]
    summary: str                   # 进入上下文的简短摘要（≤ 2000 字符）
    elapsed_s: float

class CheckResult(BaseModel):
    passed: bool
    issues: list[dict]             # 每项 {check, severity: "warn"|"fail", message}
    action: Literal["pass", "retry", "low_confidence"]

class Answer(BaseModel):
    conclusion: str
    evidence: list[dict]           # 每项 {step_index, result_ref, description}
    confidence: Literal["high", "medium", "low"]
    caveats: list[str]             # 口径说明、数据覆盖、不确定性
    time_range_used: Optional[str]
    metrics_used: list[str]
    key_numbers: list[KeyNumber]   # 由回答节点从草稿原样复制；没有草稿时为空列表。评测判分只读这个字段

class Budget(BaseModel):
    tool_calls: int = 0
    llm_calls: int = 0
    tokens: int = 0                # input_tokens + output_tokens
    input_tokens: int = 0
    output_tokens: int = 0
    elapsed_s: float = 0.0
```

### 5.3 入口

```python
def run_agent(question: str, config: AgentConfig, tool_caller: ToolCaller,
              llm: LLMClient, clarification_answer: str | None = None, *,
              tool_schemas: list[dict], followup_context: dict | None = None) -> AgentResult   # 通常传 ToolClient.tool_schemas()；缺少时抛 ValueError

class AgentResult(BaseModel):
    status: Literal["answered", "clarification_needed", "budget_exceeded", "error"]
    state: dict          # 最终 AgentState
    latency_s: float
    tokens: int
    trace_id: Optional[str] = None   # 开启 Langfuse 时为该次运行的 trace id
```

`AgentResult` 必须能直接转成第 6 节评测记录中的 `final`、`latency_s`、`tokens` 字段。

### 5.4 运行规则

- 每次发起 Agent 模型请求前，剩余时间预算至少为 1 秒，恰好 1 秒允许；不足则以 `budget_exceeded` 停止，保留最后一次异常类型（尚无异常时为空）。

- **内部状态**：AgentState 可以增加内部字段（如 draft、data_context、messages、status、重试计数），但 5.2 节列出的字段必须保留。
- **预算计数**：所有工具调用（prepare、execute、check 三个阶段）都计入 `Budget.tool_calls`，也都写入 `steps`，用 `phase` 区分；但 `max_tool_calls` **只限制 execute 阶段**的调用次数（prepare 阶段本身最多 6 次，check 阶段 1 次）。评测的轨迹约束（如 `must_call:metrics_lookup`）检查全部 steps。
- **中止**：预算超限 → `status = "budget_exceeded"`；同一工具连续出错超过上限 → `status = "error"`。中止时不再调用 LLM。
- **没有草稿时的回答**：`conclusion = "未完成分析，暂无可靠结论：<原因>"`，`evidence`、`metrics_used` 为空，原因写入 `caveats`。
- **置信度**：执行中止时一律为 low，与 self_check 开关无关；正常完成时按状态模型的既定规则。
- **超时后保留草稿**：如果 LLM 已经返回草稿，调用结束后才发现超出时间预算，保留这份草稿生成回答，`status = "budget_exceeded"`，`confidence = "low"`，不再做任何工具或 LLM 调用。
- **可观测性**：设置了 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`，以及 `LANGFUSE_BASE_URL` 或 `LANGFUSE_HOST` 之一（优先 BASE_URL）时，每次 `run_agent` 生成一条 Langfuse trace，记录全部 LLM 调用和工具调用，并把 trace id 写入 `AgentResult.trace_id`；未设置时不接入，行为与之前完全一致。
- **草稿数字规则**：`DraftAnswer.key_numbers` 只放直接回答问题所需的数字，不放中间值或辅助统计；unit 为 ratio 时一律填 0–1 之间的小数（25.99% 填 0.2599，溢价率 2% 填 0.02）。这两条同时写进草稿提示词和 `KeyNumber` 的字段说明。
- **澄清节点的数据背景**：由 `describe_schema` 的结果自动生成（列名和说明），不手工维护字段清单；因此 describe_schema 在澄清节点之前调用（phase 为 prepare）。
- **CLARIFY-01（v1.25）**：区分数据可行性说明、开放的方法咨询与缺少必要口径的事实结果请求；标准时间和已定义指标不再追问。唯一数值的输出形式本身不是澄清理由，未指明的必要口径仍需追问；不改变澄清结构或图流程。只在固定偶数调参集迭代，证据见未随仓库分发的历史归档。正式回归 `regress_v125_deepseek_full` 于2026-11-27在干净提交 `f90dc89` 完成（deepseek/full×3，185题，Judge qwen）；出处为未随仓库分发的历史归档及 `stage3/regress_v125_deepseek_full/` 原始归档。183道未改题多数正确156→164/183；明确题141/145保持不变，精确McNemar双侧p=1，只有基线对2题、只有v2对2题；误澄清14→4/165；未改AMB召回11→14/18；L3作答4→9/20。四项硬门槛通过，AMB目标达成，L3≥50%目标未达（45%）。20/555次预算中止均在L3（20/60），原因均为execute工具调用预算；未调整默认预算或再次调参。AMB 召回的提升主要在调参集（偶数题 6/8→8/8），奇数保留集只从 5/10 升到 6/10，AMB-01、105、113、115 仍未拦住；14/18 不能当作泛化效果引用（独立审查 F1）。2026-11-27 独立审查 CONDITIONAL PASS，随后合入。
- **提示词冻结**：v1.12 的修改完成后，`agent/prompts.py` 冻结。基线之后的任何提示词改动，都必须先跑回归评测，核心指标不下降才能合入。
- **规划节点的口径查询**（semantic_layer 为 True 时）：plan 的 LLM 输出除子任务外，还包括 1–4 个 `lookup_terms`（指标、维度或时间说法的短词，如「溢价成交占比」「上个季度」）。agent 用原问题和每个查询词分别调用 metrics_lookup（phase 为 prepare），按 name 合并去重后写入 `resolved_metrics`。接收端对超过 4 项的合法字符串列表按原顺序仅保留前 4 项，发给模型的 schema 仍声明 1–4 项；空列表仍拒绝，字符串内容规则不变。解析成功时将截断前项数写入内部状态 `lookup_terms_raw_count`，并追加到评测记录；未得到合法计划时为 null。

- **追问上下文（C3）**：仅显式指定来源时继承时间与标准指标，不继承车型、地区等对象筛选，不递归引用。快照 version=1，含 source_run_id、仅供展示的 source_question、bounds（data_min_date/data_max_date）、time（start/end/label/steps）与 metric（id/label/steps）；无法核实的项为 null，原因放 unverified（item/reason）。只以 execute 阶段成功 run_sql 为证据，与回答声明交叉核对；不将旧问题、结论、SQL、结果或 result_ref 注入模型。澄清、规划、执行使用同一有界来源块；无引用时输入和 state 键逐字节保持不变，入口不额外传 followup_context。
- **追问优先级**：当前问题或澄清答案中明确的时间、指标覆盖来源条件；冲突与无法核实的必要条件走现有澄清节点。clarify=False 时不注入冲突或不可核实时间，时间结果记 unknown。代码强制澄清钩子默认返回 None。仅在引用路径为首次 metrics_lookup 的 query 追加继承指标中文名，不增加调用次数。
- **沿用审计**：result.state.followup 含 source_run_id 与 time/metric，逐项保存 status、used、explicit，time 另含 silent_expansion。status 为 inherited（实际 SQL 一致）、overridden（本次明确改动）、not_used（未明确改动但 SQL 不同）、unknown（无法核实）、absent（来源无该项）、pending（先澄清未取数）。所有成功 SQL 的区间须一致；实际无日期谓词视为全库。silent_expansion 仅在 not_used 且本次区间严格包含来源区间时为 true；不得依据模型结论措辞判定。中止与错误路径同样审计，不增加模型调用。

指标审计补充（v1.32）：当前问题或澄清答案点名的指标集合不含来源指标，且成功 SQL 含被点名指标时，优先记 overridden；used 为其中唯一指标 ID，多项为 null。点名集合包含来源指标或无点名时仍按来源表达式判断 inherited；明确点名但 SQL 未执行该指标且未沿用来源时记 not_used。

### 5.5 依赖

`requirements.txt` 的完整列表（各模块只增不减）：pandas、numpy、duckdb、pyyaml、pydantic、pytest、pyarrow、matplotlib、mcp、langgraph、langchain-core、langchain-openai、langfuse、fastapi==0.162.0、uvicorn==0.54.0。

## 6. 评测

### 6.1 题目文件（`evals/tasks/*.jsonl`，一行一题）

```json
{"task_id": "L2-007", "category": "L2", "question": "...",
 "group_id": null, "expect_clarify": false,
 "gold": {"type": "value", "...": "见 6.2"},
 "constraints": ["must_call:metrics_lookup", "must_use_metric:avg_deal_price"],
 "tags": ["depreciation", "time:last_quarter"],
 "source": "m0 | llm_assisted | manual", "verified": false, "notes": ""}
```

- `category`：`L1` | `L2` | `L3` | `AMB`（歧义）| `SYN`（同义问法）。
- `group_id`：同义问法组的编号（如 `SYN-03`），同组题目的正确答案相同；其他题为 null。
- `expect_clarify`：是否应当发起澄清。AMB 题为 true，其余为 false。
- `verified`：是否经过人工核对。只有 `verified=true` 的题进入正式评测。

### 6.2 参考答案类型（`gold.type`）

| type | 字段 | 判分规则 |
|---|---|---|
| `value` | `value`、`tolerance`（相对误差，默认 0.01）、可选 `abs_tolerance`、`reference_sql` 或 `reference_py` | 回答的任一 `key_numbers.value` 与 value 的误差在容差内即为正确。容差：有 `abs_tolerance` 时用绝对误差；否则 value 绝对值小于 0.05 时用绝对误差 0.0005，其余用相对误差 tolerance。比较时对每个回答值同时尝试原值、×100、÷100（百分数与小数的换算） |
| `values` | `items: [{label, value}]`、`tolerance`、可选 `abs_tolerance`、参考来源同上 | **一一匹配**：每个 key_number 最多匹配一个 item（取误差最小的匹配方案）；全部 item 都匹配到才算正确，同时记录匹配比例 |
| `ranked_list` | `items: [{label, aliases: [...]}]`、`ordered: bool`、参考来源同上 | 每个 item 的 label 或任一 alias 须出现在 conclusion 中（忽略大小写）；ordered 按各项首次有效出现的位置排序。含英文字母仍按 ASCII 字母数字整词匹配。其余名称以数字开头时左侧不能是数字、连字符（-、–）或小数点，以数字结尾时右侧不能是数字、小数点或百分号（%、％）。纯数字区间（-、–）紧接“年”或后接月、日、连字符加数字时排除，右侧允许空白。11+ 也接受“11年以上”“11年及以上”，数字与年之间允许空白。“其他”后接类型、品牌、类别、车型、卖家、卖方、车辆时排除（允许空白），其余中文仍按子串匹配。已知局限：不识别否定句，日期与泛指搭配仅覆盖列明形式。 |
| `composite` | `parts: [gold, ...]`（每个 part 是 value / values / ranked_list 之一，各自带参考 SQL） | 所有 part 都正确才算正确；match_ratio 为各 part 的平均值。用于既要说出名称又要给出数值的题 |
| `clarify` | `acceptable_types: [...]`（ClarifyRequest.ambiguity_type 的取值） | 发起了澄清，且类型在可接受范围内 |
| `rubric` | `criteria: [{id, description, weight}]`、`must_mention: [...]`、`must_not: [...]` | LLM-as-Judge 按每条 criterion 打 0 / 1 / 2 分，加权后折算为 0–1。**通过需同时满足**：加权得分 ≥ 0.6、must_mention 全部提到、must_not 都没有出现；三项决定通过，全局检查单独审计 |

- `value`、`values` 类型可选字段 `compare_abs`（默认 false）：为 true 时比较绝对值，用于「下降多少」「差多少」这类只问幅度、正负号不影响对错的题。问「变化了多少」「是涨是跌」等方向有意义的题不要使用。
- ranked_list 的参考 SQL 返回 `label` 列，可以再返回 `aliases` 列（字符串，多个别名用 `|` 分隔，例如 `'福特|ford'`）；build_gold 据此填写 items，不需要手写。
- `reference_sql` 在 `sales_enriched` 上执行；`reference_py` 的格式为 `模块:函数`，函数接收数据库路径，返回 value 或 items。
- 参考答案的数值**一律由程序执行参考 SQL / Python 生成**，不手工填写。
- `expect_clarify=false` 的题如果被澄清节点拦下，判为错误，并计入误澄清。

### JUDGE-01 引用与全局检查（v1.26）

- 每个 must_mention 返回原始要点、mentioned 和 quotes。只有明确表达语义、mentioned=true 且至少一个非空引用、全部引用核验通过才算提到；缺少条目或引用、原文找不到引用均记入 missing_mentions。“明说”指有明确表达该要点意思的句子或表述，可以换说法，不要求复述rubric术语；只隐含、需要读者自行推断不算。不可将“没有反对”“隐含”视为明说。
- 引用仅在公开回答的 conclusion、各 caveat、各 evidence.description、各 key_numbers.name 中逐字段匹配，不在问题、rubric 或不同字段拼接串中匹配。Unicode NFKC 后去空白及普通标点，保留数字之间的小数点/逗号、负号/连字符、百分号、斜杠和数学符号；不删否定词、不改数字、不做模糊匹配。空串、仅标点或含省略号的拼接不算引用。引用存在只证明出处，不自动证明语义支持。
- criteria 同样返回 quotes。结果追加 criterion_evidence、mention_evidence、citation_failures；保留原始分项和加权分数。已确认：criteria 引用失败仅审计，不额外改分或阻断通过；must_mention 的引用失败按上条影响通过。
- 两个固定全局检查：数字与结论自洽（numeric_consistency）；不把数据外数字/事实当作分析结果（unsupported_facts）。外部常识须标明外部假设。疑似违规记入 global_violations；global_ok 只表示是否未标记疑似违规，不参与 passed，也不作为额外扣分依据。全局检查不改变原题 criteria 和 must_not；原题明确要求仍按原 rubric 判定。两类标记的记录数/次数由正式运行的分析报告单列，供人工抽查，不视为已证实的编造或矛盾。不更改各题 gold。Judge输入同时带公开key_numbers用于数值自洽对照；引文来源含公开数字条目的name，仍不将JSON键名或整段序列化内容当作自然语言引用。检查只基于公开回答，不能冒充执行SQL核验或完整事实验证；未经支持的因果断言由各题rubric和must_not约束。
- 新 rubric 审计字段追加在原九字段之后。旧记录缺字段为null（未审计），不得改写旧passed或把旧记录视为核验通过；JudgeError格式与重试规则不变。

Judge prompt v3 的四个边界示例仅来自开发样本 J2-08、J2-05、J2-02、J2-09，说明单个要点而非整篇通过标签。只在原开发集调参；冻结提交后使用独立留出集，不据新留出结果改prompt。

### 6.3 轨迹约束（`constraints`）

| 约束 | 含义 |
|---|---|
| `must_call:<工具名>` | steps 中至少有一次调用该工具 |
| `must_not_call:<工具名>` | steps 中没有调用该工具 |
| `must_use_metric:<指标名>` | 某次成功的 run_sql 中包含该指标的 SQL 表达式（去空格、转小写后比较） |
| `max_execute_calls:<n>` | phase=execute 的调用不超过 n 次 |

约束检查的结果单独记录，**不影响**结果是否正确的判定。

### 6.4 运行记录（`<输出目录>/results.jsonl`，一次运行一行）

```json
{"task_id": "L2-007", "run_id": "...", "repeat": 1, "eval_run": "baseline_1105",
 "config_name": "full",
 "config": {"model": "deepseek", "semantic_layer": true, "clarify": true, "self_check": true},
 "status": "answered", "confidence": "medium", "clarified": false,
 "final": {"conclusion": "...", "key_numbers": [], "caveats": []},
 "scores": {"correct": true, "match_ratio": 1.0, "match_transform": "none", "rubric": null,
            "constraints": {"must_call:metrics_lookup": true}},
 "failure_type": null, "failure_type_source": null,
 "trace_id": "...", "latency_s": 0,
 "tokens": {"input": 0, "output": 0, "cache_hit": 0, "total": 0},
 "steps_summary": {"prepare": 0, "execute": 0, "check": 0, "errors": 0}}
```

- `scores.rubric`：非 rubric 类型的题为 null；rubric 类型的题结构如下，此时 `correct = rubric.passed`：

```json
{"score": 0.75, "passed": true, "judge_model": "qwen_max",
 "criteria": [{"id": "c1", "score": 2, "reason": "..."}],
 "score_ok": true,
 "must_mention_ok": true, "missing_mentions": [],
 "must_not_ok": true, "violations": []}
```

- **Judge 失败**（重试 2 次后仍无法得到合法输出）：保留 agent 原本的 status，`scores.correct = null`，`scores.rubric = {"judge_error": "<原因>", "judge_model": "..."}`。这类记录不计入 L3 准确率的分母，单独统计 Judge 失败率。
- **failure_type 只标注答错的运行**（`correct = false`）。答对但违反轨迹约束的运行 failure_type 为 null，约束违反单独统计（6.7 节）。
- 每条记录增加 `git_commit` 字段（运行时 HEAD 的 commit）。
- `error_category`：可选，`network`（网络重试耗尽）| `budget`（预算中止）| `agent`（Agent 执行失败，包括连续工具错误）| `eval`（判分或运行记录生成失败）| null；`error_type`：可选，异常类名或 null。旧记录缺少两字段时读取为 null；没有可用异常对象时类型为 null。不增加 failure_type 枚举或改变“未完成”的语义。
- `scores.match_transform`：判对时记录数值的匹配方式，`"none"`（原值）| `"x100"` | `"div100"`；判错或非数值类型（ranked_list、clarify、rubric）为 null；values 各 item 都用原值时为 `"none"`，否则记用到的换算方式；composite 为各 part 匹配方式的列表。报告统计正确判定中依赖 x100 / div100 换算的次数、比例，并列出这些运行的 task_id 供抽查。
- `failure_type`：`理解错` | `口径错` | `取数错` | `计算错` | `工具调用错` | `结论过度推断` | `误澄清` | `未完成` | null。`failure_type_source`：`heuristic`（规则预标）| `human`（人工确认）。
- `lookup_terms_raw_count`：可选的正整数或 null，追加在既有顶层字段末尾，不改变原有键的相对顺序；记录合法 Plan 截断前的查询词数量（包括未截断的计划）。旧记录缺失时读取为 null，不解释成 0，也不改变续跑身份。
- `clarification`：可选，追加在 `lookup_terms_raw_count` 后的顶层末尾；澄清时记录原始 ClarifyRequest 的 `ambiguity_type`、`question`、`options`，未澄清为 null。旧记录缺失时读取为 null，不改变既有键的相对顺序或续跑身份键。依据：B3 于 2026-11-27 更新的审计约定。
- `tokens.cache_hit`：模型接口返回缓存命中数时记录，否则为 0。

### 评测层网络重试与时间预算（v1.21）

- 评测路径关闭 SDK 自动重试（`max_retries=0`），由评测层统一重试。`llm_max_retries` 仍用于非评测路径（包括 Agent CLI 和 t05_integration）。运行依赖固定 `openai==3.51.0`。
- 可重试 SDK 的 `APIConnectionError`、`APITimeoutError` 及其子类，Python `ConnectionError`、`TimeoutError`，以及 `status_code=429` 的异常；5xx 和其他错误不重试。每次模型方法调用最多尝试 4 次，退避为 1、2、4 秒。
- R1：`max_seconds` 是 Agent 单次运行的端到端时间预算，包含模型调用、评测层重试和退避；截止时间使用 Agent `budget.elapsed_s` 的同一时钟起点。Judge 不计入该预算。
- R2：每次尝试前和退避前重新检查剩余预算；发请求前及扣除拟退避时间后均须至少剩余 1 秒，恰好 1 秒允许。若不足则立即以 `budget_exceeded` 停止，保留最后一次异常类型；退避结束后按实际时钟再次检查。下一次尝试使用剩余时间内的超时额度。
- R3：每次尝试都重新设置 `timeout=min(llm_timeout_s, 剩余预算)`。预算耗尽或不足以退避后再尝试时记录 `status=budget_exceeded`、`error_category=budget`；保留最后异常类型，类型和消息写入 `stop_reason` 或 `caveats`。
- R4：预算仍有剩余但 4 次尝试耗尽时，记录 `status=error`、`error_category=network` 及真实异常类名。不得因重试新增超出剩余预算的等待或请求额度。
- 请求超时的已知限制（B9 / U2）：本地 openai 3.51.0 → httpx2 → httpcore2 的同步 HTTP/1.1 源码与假网络流测试表明，timeout 分连接、读取、写入、连接池等待等阶段计时，读取每次重新计时，并非整次请求的墙钟截止时间。读取超时异常路径会关闭未完成的底层连接；但持续在各次读取超时前返回数据可使总时长超过预算。因此单次请求最坏超出量无法给出有限上限，本任务不实现强制取消；调用返回或抛出后停止继续尝试。真实服务端慢响应、连接关闭后的服务端处理/计费仍需真实 API 冒烟验证。没有把外层线程等待当作请求取消。
- Judge 保持 6.4 的外层 3 轮；每轮 `complete_json` 的网络尝试上限为 4 次，所以持续网络失败时整道 rubric 题最多 12 次底层尝试（M1 重试约定）。Judge 不绑定 Agent 截止时间，判分规则和指标分母不变。

### 6.5 评测配置（`evals/configs.yaml`）

| config_name | semantic_layer | clarify | self_check |
|---|---|---|---|
| full | ✓ | ✓ | ✓ |
| no_semantic | ✗ | ✓ | ✓ |
| no_clarify | ✓ | ✗ | ✓ |
| no_self_check | ✓ | ✓ | ✗ |
| all_off | ✗ | ✗ | ✗ |

模型和配置可以任意组合，例如 `deepseek × full`、`qwen × all_off`。

### 6.6 Judge 模型

- `evals/report.py` 将 L3 全局检查单列在 `report.md`，并在 `summary.json` 新增顶层 `judge_global_audit`：`audited_records` 是 `scores.rubric.global_violations` 为列表的 L3 记录数；空列表表示已审计但未标记，缺失或 `null` 表示未审计、不计入分母。`numeric_consistency` 和 `unsupported_facts` 各含 `flagged_records`（一条记录同类标记只计一次）及 `total_flags`（计入所有同类标记）。汇总跨本次报告内的模型及配置，仅供人工抽查，不参与 `passed`；既有汇总键和历史归档不变。B5/B6 历史报告仍保留外置脚本统计。

- JUDGE-01：选定 qwen4-max（关闭思考，reasoning_effort="none"）；B5/B6所有被测模型统一使用该Judge。must_mention引用为通过门槛，criteria引用失败和两项全局检查仅记录。校准与旧标签采用不同全局检查口径时需单列分歧，不更改人工标签。

- 选中的题目包含 L3 时，`evals.run` 必须传入 `--judge-model`（注册表键名），否则**拒绝启动**，报错中提示：传入 `--judge-model`，或加 `--skip-l3` 显式跳过 L3 题。不设默认 Judge 模型。
- Judge 模型与被评测模型相同时，打印警告并在报告中注明（存在自我偏好的风险），但不阻止运行。
- Judge 模型写入 `manifest.json` 和每条 L3 记录的 `scores.rubric.judge_model`。

### 6.7 指标定义

| 指标 | 计算方式 |
|---|---|
| 准确率（按 category 分别统计） | correct 的运行数 / 总运行数；L3 用 rubric 通过率 |
| 任务完成率 | status 为 answered 的运行数 / 应当作答（expect_clarify=false）的运行数 |
| 澄清召回率 | AMB 题中发起澄清且类型可接受的比例 |
| 误澄清率 | expect_clarify=false 的题中被澄清节点拦下的比例 |
| 口径一致率 | SYN 组中，组内所有题的**主答案**两两相对误差 ≤ tolerance 的组数 / 组数。主答案 = 该运行 key_numbers 中与 gold 误差最小的那个数；没有 key_numbers 的运行视为不一致 |
| Judge 失败率 | L3 运行中 Judge 失败的比例 |
| 约束违反率 | 每种约束分别统计：不满足的运行数 / 带该约束的运行数（不论答案对错） |
| 错误拦截率 | 答案错误的运行中 confidence 为 low 的比例 |
| 误拦截率 | 答案正确的运行中 confidence 为 low 的比例 |
| 稳定性 | 重复运行的题中，各次 correct（AMB 题为 clarified）结果相同的题目比例 |
| Judge 一致率 | L3 题 Judge 判定与人工标注一致的比例，同时报告 Cohen's kappa |
| 成本 | 平均耗时、平均 tokens（输入 / 输出 / 缓存命中）、按注册表价格估算的平均金额 |

重复运行时，准确率等指标先按题取多数（correct 次数过半），再计算比例；同时报告不取多数时的逐次平均值。

### 6.8 运行管理

- **续跑只用于中断后补跑**：同一个 `--name` 再次运行时，以下任何一项与首次运行的 manifest 不同，**拒绝启动**：git commit、工作区是否有未提交改动、契约版本、题目文件哈希、模型集合、配置集合、重复次数、Judge 模型。需要增加模型、配置或重复次数时，使用新的 `--name`。
- 续跑时如果 results.jsonl 最后一行不完整（进程被强制终止），丢弃这一行、打印警告后继续。
- 正式评测（基线、消融、模型对比）必须在**工作区干净**的状态下运行，manifest 记录 git commit。

## 7. Web 演示层接口

### 7.1 API（前缀 /api）
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /health | 健康检查；数据库、模型注册表是否可用 |
| GET | /meta | 可用模型（只返回是否配置了密钥，不返回密钥本身）、配置项、数据覆盖范围、稀疏区间 |
| GET | /metrics | 语义层的指标和维度 |
| POST | /runs | `{question, model, config:{semantic_layer, clarify, self_check}, session_id?, context_run_id?}` → `{run_id, session_id}`，异步执行 |
| GET | /runs/{id} | 状态（queued/running/answered/clarification_needed/budget_exceeded/error）以及完成后的完整结果 |
| GET | /runs/{id}/events | SSE 事件：`tool_call`、`status`、`done`（携带结果摘要） |
| POST | /runs/{id}/clarify | `{answer}` → 新的 `{run_id}`，parent 指向原运行 |
| GET | /runs/{id}/results/{ref} | 数据预览，默认前 50 行，最多 500 行，返回列名和行 |
| GET | /runs/{id}/charts/{file} | PNG 图片，校验路径，防止目录穿越 |
| POST | /compare | `{question, model, configs:[A,B]}` → 两个 run_id |
| GET | /sessions、/sessions/{id} | 会话列表与会话内的运行 |
| GET | /data/weekly | 按周汇总成交量，含零成交周，按销售库修改时间缓存 |
| GET | /data/dimensions/{name} | 维度取值，优先使用语义列字典，否则只读查询最多 50 个非空不同值 |
| GET | /eval/runs | 已有评测运行列表（读取 runs/eval/*/manifest.json） |
| GET | /eval/{name}/summary | summary.json |
| GET | /eval/{name}/records | 分页并支持筛选：category、config、correct、failure_type、error_category |
| GET | /eval/{name}/records/{run_id} | 单条记录，附该次运行的 tool_calls |

**C3 来源引用**：POST /runs 的 context_run_id 可选；带引用必须同时提供 session_id，否则 422。来源不存在或跨会话均返回 404、同一正文「来源运行不可用」；同会话但未完成、非 answered 或 confidence=low 返回 409 与不含运行内容的中文原因。时间与指标均不可核实返回 409「上一条分析没有可沿用的已核实条件」。Start 与 Compare 保持 extra='forbid'；/compare 携带引用返回 422。

来源在创建运行的同一 BEGIN IMMEDIATE 事务中校验并冻结。详情返回 context_run_id、解析后的 context_snapshot 及 result.state.followup；followup_candidate 实时预览返回 eligible/reason/time/metric，提交时重新核验。会话历史返回引用与沿用结果，列表项包含 context_run_id。澄清续接保留 parent_run_id 的既有含义，并复制原 context_run_id/context_snapshot，不重新挑选或验证来源。离线演示不得伪造沿用。

### 7.2 数据模型（SQLite）
- `sessions(id, title, created_at)`
- `runs(id, session_id, parent_run_id, question, clarification_answer, model, config_json, status, agent_session_dir, result_json, latency_s, tokens, cost_estimate, trace_id, error, created_at, finished_at, error_type, error_category, context_run_id, context_snapshot)`

context_run_id TEXT 与 context_snapshot TEXT（JSON）可空；History.start 通过 PRAGMA table_info 为旧库补列，重复启动幂等。旧记录视为无引用。快照冻结后不随来源修改或新运行变化。

运行 config.max_seconds 默认 120，范围 1–600（秒）。同一 parent 只接受一次澄清，重复提交返回 409。工具事件与坏行 warning 的 seq 为从 1 开始的日志行号，重放时稳定。

评测归档只读。records 从第 1 页开始，page_size 默认 50、最大 500，返回 total、page、page_size、items。详情返回 record、manifest 中的 task 以及 tool_calls。旧记录缺失的 error_category 为 null。列表项与详情 record 均返回 error_category_present，表示归档是否保存了该字段。failure_bucket 为看板展示的失败分类，正常记录为 null。对缺少 error_category 的旧失败记录，按归档异常类名推断可重试网络故障，其余标记为“旧记录未分类”；Judge 故障按判分记录归为基础设施失败。

运行详情的 error_category 取 network、budget、agent 或 null。error_type 只记录最后一次异常的类名；没有异常或旧记录无法还原时返回 null。预算中断保留引发重试的最后一次异常类型。

### 7.3 Web 工具后端

Web 应用启动时读取 `TOOL_BACKEND`；未设置时为 `inprocess`，设为 `mcp` 时使用本地 stdio MCP 子进程。只接受这两个值（空串也不接受），否则启动报错并列出合法值。Docker Compose 从调用环境透传该变量，默认不设置。

# C3 多轮条件继承评测

## 功能与边界

用户选定上一条已完成的分析作为引用。系统只继承已核验的时间范围和指标，不继承车型、地区等筛选条件；本次问题明确给出的条件优先。来源时间无法核实时先澄清。

文件依据为 `C3/live_scenarios.json` 的 `groups[].expected`，以及 `tests/fixtures/c3_round2/ledger.json` 中的 `followup_context`、`followup` 和运行状态。引用不是对上一轮全部条件的自动沿用。

## 验收方法与冻结门槛

场景与规则保存在 `C3/live_scenarios.json`，驱动为 `scripts/c3_live_acceptance.py`，独立判定为 `scripts/c3_judge.py`。

| 场景 | 检验内容 |
| --- | --- |
| G1 | 换对象：从车型成交量追问其中某车型的平均成交价 |
| G2 | 换地区：沿用时间和指标，改问另一地区 |
| G3 | 改时间：用本次明确给出的时间替换来源区间 |
| G4 | 改指标：从成交量改问平均成交价 |
| G5 | 检验来源时间不可核实时的处理 |
| G5a | 观察含糊时间追问（如“去年同期呢？”）的澄清行为，为观察项，不计入硬门槛 |
| G6 | 无引用的新问题，不应带入引用条件 |
| G7 | 第二轮新增留出场景：从最近 30 天成交量前五的品牌，追问其中某品牌的平均成交价 |
| G8 | 第二轮新增留出场景：从最近 30 天的平均成交价，改问最近 90 天 |

G1–G4 每类重复 2 次，每次带引用追问均配无引用对照。对照在同一会话中提交相同追问，但不传引用标识。G7/G8 同样各重复 2 次，单列为留出结果，不计入条件正确门槛。重复次数与执行方式分别见场景文件的 `repeats` 和驱动的 `execute_plan`。

门槛事先冻结在场景文件的 `gates` 中：G1–G4 带引用条件正确至少 7/8；带引用静默扩大为 0；G5 与 G6 各为 2/2；来源不合格少于 3 个，否则整轮无效。留出场景不进入条件正确门槛，但其带引用运行仍纳入静默扩大检查。

“条件正确”要求所有主 SQL 的日期范围和对象筛选均满足声明的期望，不因主问题的数值正确而忽略额外对比查询。数值核对单列，不进入该门槛。没有主 SQL 或日期不可解析时，静默扩大单列为无法判定，不能当作已由 SQL 确认安全。依据为场景文件的 `rules` 和判定脚本。

三个冻结文件的 SHA-256 如下，与第二轮 `final_summary.json` 的 `hashes_after` 一致：

| 文件 | SHA-256 |
| --- | --- |
| `C3/live_scenarios.json` | `3fed21ef4437a440431957045af42eeb65371e48df66d00499063a84ff5a4adb` |
| `scripts/c3_judge.py` | `799972ed4eb6fe6a9906afb50241fe4eb39f3ec89bd07ed7d9f584d1adfc26be` |
| `scripts/c3_live_acceptance.py` | `47e9949e37d25097b4c5d5ad2870cdec27c331843107ed13fe6c6a2b2909a819` |

## 第一轮结果

G1–G4 带引用条件正确为 5/8，未达门槛，`passed=false`。依据为 `tests/fixtures/c3_round1/judgment.json` 的 `reference_correct`、`denominator` 和 `passed`。

未通过的运行都额外查询了对比条件：G2 的第 2 次带引用运行查询了同期全部地区；G3 的两次带引用运行又查询了旧时间区间，其中一次将新旧区间写在同一条联合查询中。对应主 SQL 保存在该文件的 `rows[].primary_sql`，完整运行保存在同目录的 `ledger.json`。第一轮结果原样保留，不因第二轮结果而改写。

## 第二轮结果

| 项目 | 原始计数或结果 | 文件依据 |
| --- | --- | --- |
| 同一批 G1–G4 带引用条件正确 | 8/8 | `judgment.json`：`reference_correct`、`denominator` |
| 带引用静默扩大 | 可判定 11 次中 0 次；另有 5 次无法按 SQL 判定 | `judgment.json`：`silent_expansion`、`silent_expansion_determinable`、`silent_expansion_undeterminable` |
| G5 | 2/2 | `judgment.json`：`paired.G5.reference.correct`、`g5_triggered` |
| G5a | 带引用 2/2 先澄清、未执行 SQL | `judgment.json`：对应行的 `clarified`、`execute_calls`；`ledger.json`：对应运行状态与步骤 |
| G6 | 2/2 | `judgment.json`：`paired.G6.control.correct` |
| 来源不合格 | 0/16 | `final_summary.json`：`all_source_ineligible`、`all_source_total` |
| 留出 G7/G8 带引用条件正确 | 3/4 | `judgment.json`：`heldout.reference_correct`、`heldout.denominator` |
| 真实运行总数 | 50 次 | `final_summary.json`：`actual_runs`；`ledger.json`：`runs` |
| 不计缓存的费用估算 | 约 1.71 元 | `final_summary.json`：`cost_cny_uncached`、`cost_is_usage_estimate` |

本节文件均位于 `tests/fixtures/c3_round2/`。第二轮判定为 `valid=true`、`passed=true`。

无法按 SQL 判定的 5 次带引用运行是 G5 两次、G5a 两次和 G8 第 1 次；它们均先澄清，未执行 SQL。依据为 `judgment.json` 中的 `undeterminable_reasons`，以及 `ledger.json` 中对应运行的 `status`、`clarification` 和 `steps`。

留出组未通过的是 G8 第 1 次带引用运行：来源指标核验不唯一，`followup_context.metric` 为 `null`，`unverified` 的原因是 `ambiguous_metric`，系统因此多问了一次指标澄清，未执行主 SQL。该次仍按冻结口径记为未通过。

无引用对照中，有 4 次在追问“其中某品牌或车型的均价”时丢掉了时间窗口，分别为 G1 和 G7 的各两次。对应 `judgment.json` 行的 `silent_expansion=true`，主 SQL 未包含日期限制。这些是对照侧的观察，不并入带引用静默扩大计数，也不换算为提升幅度。

## 局限与记录边界

每场景仅重复 2 次，只使用单一模型和单一数据集，样本很小。模型配置见场景文件的 `model`；数据范围及运行上下文见场景文件的 `bounds` 和账本中的 `data_context`。

G1–G4 是第一轮失败后针对性改进再测的同一批场景，不是独立测试集；G7/G8 是第二轮新增的留出场景，其结果单列。本文只报告原始计数，不据此推断总体表现或计算提升幅度。

结果文件在版本与授权溯源方面只记录冻结文件哈希，不含授权口令和提交号，因此不能仅凭结果文件还原完整授权过程或绑定具体代码提交。第二轮哈希记录见 `final_summary.json` 的 `hashes_after`。

## 不调用模型的精确回归

在仓库根目录、使用已安装项目测试依赖的 Python 环境运行：

```bash
python -m pytest -q \
  tests/test_c3_acceptance.py::test_second_round_first_acceptance_exact_regression \
  tests/test_c3_acceptance.py::test_second_round_live_acceptance_exact_regression
```

两条测试分别读取仓库内 `tests/fixtures/c3_round1/` 和 `tests/fixtures/c3_round2/` 的账本与判定文件，调用冻结判定脚本的 `summarize`，不发起模型请求，也不需要销售数据库。文件缺失会失败，不会跳过。

第一条测试保持第一轮已有字段和逐行结果一致，并对后续新增分组的汇总键作兼容比较；第二条测试要求整个判定对象完全相等，且 `valid`、`passed` 均为 `True`。这是验证保存结果与判定代码一致的方法，不是重新进行真实验收。

# v2 车辆拍卖业务数据集

本数据集用于在车辆拍卖领域验证多表查询、时间口径、关联关系和数据一致性。它由 v1 单表成交库派生，包含八张业务表及附属元数据表。生成器和测试不调用模型，不需要联网。

价格、估值、车况、里程、日期、卖方、地区、车辆属性来自公开数据集的真实记录，流程字段为合成。每笔 v1 成交都保留，`deals.deal_id = sales.sale_id`，成交价格不改写，后来退车的成交也保留原金额。真实车的车辆属性取各次成交的非空众数，并列取该值对应的最小 `sale_id`；全空保持 NULL。合成未售出车辆复制来源行的属性，使用新 VIN，其流程不产生真实成交。

合成部分包括流拍链、撤拍、待定、保留价、起拍价、非成交现场出价、检测时间和渠道、流拍检测读数、损伤标记、佣金、买方编号和退车流程。全部业务参数在 `data/v2/params.yaml`，规则在 `data/v2/rules/`。合成参数是假设，可调，不代表真实统计；佣金阶梯为自拟。不分发数据，生成器读取用户自行取得并构建的 v1 库。

## 表与字段

| 表 | 粒度与主键 | 字段 |
|---|---|---|
| vehicles | 一车一行，vin | vin、year、make、model、trim、body_type、transmission、color、interior、first_seen_date |
| auction_lots | 一次上拍一行，lot_id | lot_id、vin、inspection_id、seller_id、state、auction_date、run_number、mmr、reserve_price、start_price、high_bid、bid_count、status |
| inspections | 一次检测报告上传一行，inspection_id | inspection_id、vin、inspected_at、odometer、condition_grade、grade_scale、report_version、damage_count、has_structural_damage、inspector_channel |
| deals | 一笔成交一行，deal_id；lot_id 唯一 | deal_id、lot_id、deal_date、deal_type、hammer_price、buyer_fee、seller_fee、buyer_total、status、cancel_date、buyer_id |
| makes | 一种规范品牌一行，make | make、make_cn、make_tier、origin |
| sellers | 一个卖方一行，seller_id | seller_id、seller_name、seller_key、seller_type、deal_count |
| regions | 一个州或省地区一行，state | state、state_cn、region、region_cn、country |
| body_types | 一种规范车身类型一行，body_type | body_type、body_type_cn |

四张维表原样复制 v1。附属 `meta(key, value)` 记录截止日、稀疏区间、种子、各表行数和三个时间字段的范围，不属于八张业务表。列级说明在 `semantic_v2/columns.yaml`。

默认全量有 vehicles 565,554 行（真实车 550,284、合成车 15,270）、auction_lots 789,828 行、inspections 735,900 行、deals 558,799 行；makes 55、sellers 14,212、regions 69、body_types 9 行。v1 成交为 558,799 行，v2 额外上拍 231,029 行；额外上拍不是额外成交。

## 查询与时间口径

- 成交上拍为 `sold` 或 `post_sale`。v1 迁移对照包含后来退车的所有成交，用真实 `auction_date` 对照 v1 `sale_date`。
- 默认业务成交类指标仅统计 `deals.status = 'completed'`，价格为 `hammer_price`，不含佣金，时间用 `deal_date`。
- 上拍类用 `auction_date`。上拍量排除 `withdrawn`；成交率与流拍率的分母为 `sold + post_sale + no_sale`，排除撤拍和待定。
- 检测类用 `inspected_at`。旧量表 `50pt` 除以 10，换算到 1–5 分。`inspection_count` 按 `(LOWER(vin), inspected_at)` 去重；`avg_condition` 和 `avg_odometer` 包括重复上传。
- 检测关联用 `auction_lots.inspection_id = inspections.inspection_id` 并采用 LEFT JOIN。不要按 VIN 连接全部检测报告，否则会扇出。检测与车辆关联使用 `LOWER(inspections.vin) = vehicles.vin`。
- `grade_band` 将有报告但缺评分的情况归入“无检测”；该标签不等价于仅检查 `inspection_id IS NULL`。

## 复现与确定性

使用已安装的项目依赖，在仓库根目录执行。输入库应设为只读，已有输出需显式使用 `--overwrite`；写入失败时会保留 staging 临时库供检查。

```sh
python -m data.v2.generate --v1-db data/car_sales.duckdb --out data/car_auction_v2.duckdb --report-dir reports/v2/full
python -m data.v2.sensitivity --v1-db data/car_sales.duckdb --report-dir reports/v2/sensitivity
python -m pytest -q -rs tests/test_v2_consistency.py tests/test_v2_sensitivity.py
```

默认种子 `20261203`。具名随机流通过 `SeedSequence.spawn` 派生，名单顺序固定；读取和编号显式排序，连接 `threads=1`，不使用 Python 内置 `hash()`。轮次按 `(vin, sale_date, sale_id)` 处理，同日成交再按 `sale_id` 排。

均匀抽样先取 `rng.random`，再分步乘加，避免 FMA 的平台舍入差异。合成金额取整到分，真实成交上拍的 `high_bid`、`mmr` 及成交价格保留原值；生成检测里程在上下界裁剪后向下取整到整英里，检测时间精确到秒。检测编号按原始抽样时间分配，之后保持不变。inspection_id 是代理键，不保证与检测时间同序。检测时间校正不会重新分配编号或改变上拍引用。

表哈希在数据库读取后按主键稳定排序，先编码列名和 dtype 的紧凑 JSON，再加入换行及 `pandas.util.hash_pandas_object(..., index=False)` 的小端 uint64 字节，计算 SHA-256。`data/v2/golden_hashes.json` 保存默认全量八表哈希和 numpy、pandas、duckdb 版本。依赖版本或表内容不一致时测试明确失败；更新 golden 需要显式评审，不能静默跳过。哈希保证针对记录的依赖版本，不承诺跨所有版本不变。

敏感性实验按 VIN 的 SHA-256 阈值确定性抽取 5%，不使用随机流。对 `no_sale_base`、`cancel_base` 分别乘 0.5 和 1.5，并用默认种子加 1、加 2 的两个实验种子。真实成交、成交上拍真实字段、真实车属性及四张维表投影哈希必须相同，流拍率和退车率分别随对应参数单调变化。真实车投影不包含随上拍流程变化的 `first_seen_date`。

## 已知脏数据

| 类别 | 内容与默认全量计数 |
|---|---|
| E1 | 保留真实缺失：condition 11,794、odometer 166、make 10,301、body_type 13,195、transmission 65,351；车况和里程不回填 |
| E2 | 非撤拍上拍缺检测 23,652/782,864；成交上拍缺检测 16,925/558,799，均约 3% |
| E3 | 重复上传 3,661 行；复制行重新编号，其他字段相同，复制行没有上拍引用 |
| E4 | 同 VIN 多次上拍及多份检测，不能直接按 VIN 联接成交与全部检测 |
| E5 | legacy 原报告 38,839 行，含重复副本 39,023 行；50pt 量表及 VIN 大写只用于 2015-01-01 前的报告 |
| E6 | 价格口径多义：落槌或议定成交价、现场最高出价、估值、佣金和买方总额；全部 558,799 笔成交保留 |
| E7 | 拍后议价 43,240 笔，成交日比上拍日晚 1–3 天；跨月 1,835 笔 |
| E8 | 截止日 T=2015-07-21；pending 30 行，本次被截止日抑制的退车为 0，不生成超出 T 的退车日 |
| E9 | 上拍状态混合：sold 515,559、post_sale 43,240、no_sale 224,035、withdrawn 6,964、pending 30；撤拍的 mmr 为 NULL |
| E10 | 退车 10,434 笔；cancel_date 只在 cancelled 时有值，原金额保留，默认有效成交排除退车 |
| E11 | 2,547 个 VIN 有非空多值属性冲突，非空众数归并会抹平各次成交的不同值 |
| E12 | v1 相邻行里程回退 183 条，同日 5、跨日 178；跨 NULL 读数后总账 184 条，全部原样保留，172 次在检测上表现为下降并逐项映射；按检测时间或上拍顺序统计，生成新增回退均为 0，注入里程异常 0 |
| E13 | 原始日期稀疏：2014-01-01～2014-12-14、2015-03-16～2015-05-17、2015-06-22～2015-07-21；上拍日和成交日元数据保留这三段 |

## 已知局限与验收边界

车辆属性取非空众数，因此 v1 中缺品牌的 69 笔、缺车身的 1 笔成交在 v2 中被补全；按品牌分组时与 v1 的差异全部来自这些行。另有 10,232 笔无法补全的 NULL 品牌成交：源记录中该车所有上拍均无品牌，保持 NULL，不推断。全量品牌缺失精确对账为 `10,301 = 10,232 + 69`。品牌×车身×90 天迁移对照使用 v1 源品牌和车身都非空的共同成交样本，补全行另列账；其他迁移口径保留全量。

属性对照分别计数非空相等、非空不等、源 NULL 而车辆非 NULL。非空不等由独立复算的多值冲突解释，缺失补全由同 VIN 其他真实成交及其非空众数解释。车辆 NULL 而源非空不允许出现。

无检测成交整体退车率为 `286/16,925 = 1.69%`，有检测整体为 `10,148/541,874 = 1.87%`。有检测组包含损伤车，损伤项的正贡献抬高整体率，因此整体组间比较不能单独解释检测缺失的影响。同条件验收比较无检测与有检测且 `damage_count=0`、`has_structural_damage=false` 的成交，后者为 `620/76,544 = 0.81%`，该比较方向成立；不把整体率差异解释为检测缺失的因果结论。

v1 末尾几天成交很少，pending 和右截断效应很小；边界逻辑另用构造数据验证。约 3% 成交缺检测，其原始车况、里程不能通过检测表取得。生成检测值受前后真实读数和上一份非空干净读数约束；真实回退段取后一真实读数并记原始回退账，脏数据在干净值生成后注入。合成车以最后一次非撤拍上拍为锚点，有检测时读数等于来源里程，不强制补报告。

流拍、保留价、佣金、损伤和退车为合成假设，只检查方向和声明的量级。可信区间为成交率 [0.60,0.85]、成交上拍平均轮次 [1.25,1.50]、买方佣金比例 [0.02,0.08]、拍后议价占比 [0.05,0.12]、退车率 [0.01,0.025]；量级统计含后来退车的记录。构造库的比例断言仅在 n≥50 时使用 `max(0.1p, 3*sqrt(p(1-p)/n))` 容差，n<50 只报告，原因是小样本抽样波动；真实全量比例继续要求相对误差严格小于 10%。

新建检测日期不早于同一车辆上一次上拍日、不晚于本次上拍日；首次检测可早于最小上拍日最多 10 天。原始提前天数抽样保留，越界时只移动日期；若完整时间不晚于前一份新建报告（含 legacy），依次调整为前一份已校正时间加 1 秒，并检查不跨日、不越界。E3 副本跟随原件时间，独立报告的同 VIN 同时间组为 0。当前语义文件只由测试中的最小装配器验证，尚未接入 agent、现有加载器、服务或评测框架。

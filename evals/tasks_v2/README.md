# 车辆拍卖领域参考题复现

在仓库根目录、安装了项目依赖且已有 golden 数据库 `data/car_auction_v2.duckdb` 的环境中执行：

```sh
python -m evals.tasks_v2.author_multitable_questions --out reports/v2/reference_rebuild
```

输出目录必须不存在；重复运行时换一个新目录。脚本先核对数据库八表摘要，再从脚本中的题干、口径及手写 SQL 重建并计算答案。现有题库只用于最后的原始字节比较，不作为生成输入；若任何字节不同，命令报错且不写输出文件。

输出保留现有两个分区：`tasks.jsonl` 包含 86 道参考题，`gold.jsonl` 包含 36 道同义表达参考题、14 道追问题和 12 道开放分析题。总计重新计算 122 道 SQL 参考题，另保留 26 道非 SQL 题。

成功时输出 `byte_equal: true` 和 SHA-256。哈希输入为文件原始字节：

| 文件 | SHA-256 |
| --- | --- |
| tasks.jsonl | 76941f01e922257209614616e21eadf91c6d80dad62352c9bb12c130c3bdd635 |
| gold.jsonl | 47b592808b12288b45d5e90e9b57b6c280733dcb0ad6a3ae3dd8ded2c20e5eba |

编译器与另行手写的参考 SQL 在 122 题上结果一致；另有 16 道陷阱题证明能识别错误口径。

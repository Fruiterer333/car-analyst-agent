# 本地交付与评测归档

## 容器边界

`docker compose up --build -d`构建Python后端与React/nginx前端。后端仅在Compose内部网络监听，前端只发布宿主机127.0.0.1:8080；可用DEMO_PORT更改宿主端口。SSE代理关闭缓冲。DuckDB与评测归档为只读挂载，交互运行与SQLite历史使用独立命名卷。

默认DEMO_MODE=offline，即使宿主环境已有模型密钥也使用DemoLLM，不发模型请求。DEMO_MODE=live才创建真实模型接口；其他值拒绝启动，防止拼写错误意外联网。不要把密钥写入Dockerfile、构建参数、仓库文件或截图。容器内不启用Langfuse。

离线DemoLLM已有固定车型成交量SQL、图表和时间口径澄清流程，只用于展示界面和工具链。真实能力由历史评测与独立冒烟记录说明。

## 归档导入

`scripts/import_evaluations.py`接受已有访问权限的本地评测归档与原基线工作区，复制manifest、results及tool_calls。来源不写入、不删除；目标存在不同内容则报错。数据位于git忽略的runs/eval，报表通过原有evals.report生成。

派生新Judge视图保留原Agent回答、run_id、eval_run、commit、tokens、scores.correct及其他所有字段，只更新匹配run_id的26个scores.rubric。manifest.derivation保存源结果哈希、重评哈希、脚本哈希、字段列表与Judge提交。Judge顶层元信息改为qwen4。API与现有报表始终优先使用rubric.passed，故不会把历史scores.correct误作当前判定。

工作区有本地runs/eval时优先使用本地归档；未导入时沿用主checkout回退行为。DEMO_EVAL_RUNS/DEMO_EVAL_REPORTS可以显式指定。错题详情先找该归档tools/<run_id>/tool_calls.jsonl，再回退旧工具日志目录。所有路径仍走已有的路径验证。

B6归档不添加伪造full记录；界面说明full位于B3新Judge视图。新旧Judge视图明确分开。看板成本沿用现有Agent token估算，不冒充含Judge/未知usage预留的实验控制账。

## 已知交付约束

镜像首次构建需要网络，下载Python、Node、nginx、中文字体和依赖；“离线模式”指运行时不调用模型，不表示首次构建完全离线。构建依赖使用仓库requirements.txt与package-lock.json；不会将本机虚拟环境打进Linux镜像。

销售CSV与数据库、历史评测归档不入库。新使用者需自行准备有权使用的数据；没有导入归档时看板为空。Docker配置对数据库绑定禁止自动建目录，以便缺失时明确报错。

评测报告已定稿，见 [评测报告](evaluation_report.md)。该报告记录早期 v1 评测基线与实验归档；当前主评测结果以 README 的 v2 正式评测为准。之后如有新实验，须另行标明出处与版本。

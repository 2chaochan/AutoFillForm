# 项目指标评测

## SpreadsheetBench Verified

[基线和逐题数据](../docs/metrics/verified/2026-12-16-baseline.md) · [所有报告](../docs/metrics/README.md)

安装可选依赖 `python -m pip install -e ".[dev,benchmark]"`。执行 `python -m benchmarks.verified` 校验数据与比较器，首次运行需下载。执行 `python -m benchmarks.baseline` 会发起付费请求。按基线报告中的命令使用 Windows Excel 评分。

离线探测脚本集中在 probes 目录，原有单项探测命令在 benchmarks 后增加 probes，例如 `python -m benchmarks.probes.import_coverage`。datasets 保存数据集与比较器，results 保存原始预测、数据库及调用记录，两个目录均由 Git 忽略。

## 合成业务任务

运行器使用真实模型 API、合成 Excel 和实际 FillAgent/ToolManager 执行流程，按产物判定结果。凭据文件及原始评测目录均被 Git 忽略。

## 运行

在项目根目录、已安装开发依赖的虚拟环境中运行：

```powershell
.\.venv\Scripts\python -m pytest --junitxml=.pytest-results.xml
.\.venv\Scripts\python benchmarks/run_metrics.py
```

凭据默认从本机 `.env` 读取，使用 `FILL_AGENT_API_KEY`、`FILL_AGENT_BASE_URL` 和 `FILL_AGENT_MODEL`。该文件被 Git 忽略，不要提交凭据。也可使用 `--credentials` 指定其他本地配置路径。

运行结果保存在 `benchmarks/results/日期时间/`。`manifest.json` 在运行前固定输入、任务和期望结果；`Txx/trace.json` 保存模型上下文、工具调用、交互答案和 API usage；`task_results.json`、`token_replay.json` 和 `summary.json` 保存统计。支持通过 `--resume benchmarks/results/具体运行目录` 恢复尚未执行的任务，不会重跑已有任务或选择性覆盖失败结果。

## 端到端任务口径

- 固定 20 个任务，各执行一次，无成功后挑选样本；涵盖筛选、聚合、Top5、空结果、跨文件关联、异构字段、多表合并和分别导出。
- 使用 30 名虚构学生及确定性生成的获奖记录，不读取现有用户 Excel 或数据库。
- 每个任务拥有独立数据库、输出目录和记忆目录。主循环上限为 20 轮；每任务最多 40 次 HTTP 响应，并在请求入口检查 240 秒耗时上限，单次 HTTP 超时 60 秒。这不是强制中断正在执行请求的硬实时期限。
- 主 Agent、参数校验、Hook、SQL 执行、文件导出、Todo 和记忆提取沿用当前实现；人工确认由固定规则回答，访问仅允许本任务声明的输入输出文件。
- 严格成功要求：输出文件存在、表头及字段顺序正确、行内容与独立 Python oracle 相同、实际执行导入/查询/导出、正常结束且 Todo 全部完成。
- 行内容按多重集合比较，不评价行顺序；明确标记为数值的汇总列规范化小数表示，其他字段不转成数值。
- 另报“产物正确率”，避免把产物正确但工作流未正常结束的任务与严格成功混淆。

## 模型模式

本次凭据指定 `deepseek-flash`。探测发现其默认思考模式不支持 `tool_choice="required"`。评测注入的 SDK 传输显式传入 `thinking.type=disabled`；生产 Agent 循环不变，但这项模式覆盖仅存在于评测适配器，当前 CLI 并未因此获得默认模式兼容性。

本脚本的模式选项针对 DeepSeek 服务，不是任意 OpenAI 兼容服务都接受的通用参数。官方说明见 [DeepSeek 思考模式](https://api-docs.deepseek.com/guides/thinking_mode/) 和 [工具选择限制](https://api-docs.deepseek.com/api/create-chat-completion/)。

## 输入 Token 对比口径

将固定顺序的真实任务轨迹拼接，在累计第 4、8、12、16、20 个任务后取 5 个上下文快照。对每个快照分别发送原始历史和默认 ContextCompactor 处理后的历史，保持相同模型、工具 Schema 与末尾提示，关闭工具执行且仅生成最多 8 个输出 Token。

计数使用 API 返回的 `usage.prompt_tokens`，包括缓存命中的逻辑输入 Token，不使用字符数估计，不等同于账单节省。

```text
每个快照降低率 = (原始输入 Token - 压缩输入 Token) / 原始输入 Token
平均降低率 = 5 个快照降低率的算术平均
加权降低率 = 1 - 压缩输入 Token 总和 / 原始输入 Token 总和
```

这是固定轨迹的单次请求输入长度对比，不是 20 个独立任务的完整运行成本 A/B 测试。默认阈值下，短任务可能完全不触发压缩；Reactive 超限恢复也不一定在此次真实请求中触发。不要把此指标表述为所有业务请求的平均 Token 节省。

## 自动化测试数量

离线测试数量从 pytest 的真实执行结果统计。API 评测任务和 Token 回放不混入 pytest 数量，也不通过新增重复测试提高项目测试数。

## 2×2 主循环消融

在项目根目录执行以下命令。第一条会使用本机 .env 发起真实 API 请求，默认 20 个任务各跑四组，最多 8 个工作进程。可用 --limit 1 --workers 1 做小规模试跑。

```powershell
.\.venv\Scripts\python -m benchmarks.ablation
$run = Get-ChildItem benchmarks/results -Directory -Filter 'ablation-*' | Sort-Object Name -Descending | Select-Object -First 1
.\.venv\Scripts\python -m benchmarks.verify_ablation $run.FullName
```

每个任务在同一进程顺序执行四组，每组运行前新建同名 work 目录，结束后改名归档。这样模型看到的路径相同，各组数据库、输出及记忆相互独立。不同任务用独立进程，避免 cwd 和 input 的替换相互干扰。按任务编号循环轮换起始组。base 关闭两项，schema 仅精简工具说明，pace 仅调整请求间隔，both 同时开启。该脚本显式构造 Settings，不读取 .env 中的优化开关。

离线复核命令检查相同任务的提示、CSV、调用配对和成功 HTTP 响应的输入用量，输出 verified.json。原始轨迹和本机路径只留在被忽略的 results 目录。常规 run_metrics.py 会使用当前 Settings 默认值，跨版本请新建运行目录，避免混用旧轨迹。

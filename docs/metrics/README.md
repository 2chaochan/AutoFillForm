# 评测报告索引

## SpreadsheetBench Verified

| 日期 | 实验 | 结果 |
|---|---|---|
| 目标校验复测 | [固定 50 题在线复测](verified/target-retest.md) · [逐题 JSON](verified/target-retest.json) | 21/50 通过，49/50 生成文件 |
| 目标校验 | [写入范围与纠错回放](verified/target-policy.md) | 原 48 次范围拦截中 42 次通过写入，单独检查候选答案 |
| 第二阶段复测 | [固定 50 题对照](verified/phase2-comparison.md) · [逐题 JSON](verified/phase2-comparison.json) | 16/50 通过，35/50 生成文件，输入 Token 较初始基线下降 33.3% |
| 第二阶段 | [上下文与执行成本回放](verified/phase2-cost.md) | 209 次有效初始快照读取，解析次数减少 76.1% |
| 第一阶段 | [50 题对照](verified/phase1-comparison.md) · [归因](verified/phase1-diagnosis.md) · [写入回归](verified/phase1-writer.md) | 16/50 通过，48/50 生成文件 |
| 12 月 16 日 | [50 题开发基线](verified/2026-12-16-baseline.md) · [逐题 JSON](verified/2026-12-16-baseline.json) | 17/50 通过，40/50 生成文件。8 题重启，按中断失败计算为 15/50 |
| 12 月 15 日 | [副本写入与评分](verified/2026-12-15-writer-adapter.md) | 378/400 通过指定位置写入检查 |
| 12 月 15 日 | [导入消融](verified/2026-12-15-import-coverage.md) | 566 张非空表导入，574 张表均可读取指定区域 |
| 12 月 15 日 | [数据审计](verified/2026-12-15-verified-audit.md) | 400 对工作簿，记录命名异常与原始导入覆盖率 |

后续按相同题号、模型、工具和预算对比。导入、写入检查单独报告，模型答题结果见 50 题基线与对照。逐题 JSON 保留运行当时的代码哈希，整理目录后探测模块位置与导入语句已更新。

## 合成业务任务

- [CSV 验证与纠错](2026-12-13-verification.md)
- [工具说明和请求调度消融](2026-12-13-harness-ablation.md)
- [初始任务集与上下文回放](2026-11-26-metrics.md)

[评测命令](../../benchmarks/README.md) · [返回项目](../../README.md)

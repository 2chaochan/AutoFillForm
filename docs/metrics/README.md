# 评测报告索引

## SpreadsheetBench Verified

| 日期 | 实验 | 结果 |
|---|---|---|
| 12 月 16 日 | [50 题开发基线](verified/2026-12-16-baseline.md) · [逐题 JSON](verified/2026-12-16-baseline.json) | 17/50 通过，40/50 生成文件。8 题重启，按中断失败计算为 15/50 |
| 12 月 15 日 | [副本写入与评分](verified/2026-12-15-writer-adapter.md) | 378/400 通过指定位置写入检查 |
| 12 月 15 日 | [导入消融](verified/2026-12-15-import-coverage.md) | 566 张非空表导入，574 张表均可读取指定区域 |
| 12 月 15 日 | [数据审计](verified/2026-12-15-verified-audit.md) | 400 对工作簿，记录命名异常与原始导入覆盖率 |

后续按相同题号、模型、工具和预算对比。导入、写入检查单独报告，只有第一行评价模型答题结果。逐题 JSON 保留运行当时的代码哈希，整理目录后探测模块位置与导入语句已更新。

## 合成业务任务

- [CSV 验证与纠错](2026-12-13-verification.md)
- [工具说明和请求调度消融](2026-12-13-harness-ablation.md)
- [初始任务集与上下文回放](2026-11-26-metrics.md)

[评测命令](../../benchmarks/README.md) · [返回项目](../../README.md)

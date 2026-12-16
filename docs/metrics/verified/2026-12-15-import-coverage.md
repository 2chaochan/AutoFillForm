# Verified 400 导入与原生读取对照实验

2026-12-15 · [数据版本与基线](2026-12-15-verified-audit.md) · [实验脚本](../../../benchmarks/probes/import_coverage.py)

在项目根目录运行 `python -m benchmarks.probes.import_coverage`。逐题明细保存到 benchmarks/datasets/verified/coverage.json。只处理输入工作簿，不向模型提交数据。每题每组独立临时数据库。

|模式|导入 Sheet / 574|所有 Sheet 导入 / 400|至少一张表 / 400|
|---|---:|---:|---:|
|严格模式|365|237|274|
|仅字段去重|479|321|351|
|仅自适应投影|523|354|369|
|组合，实际工具分发|566|393|400|

严格模式保留原有字段冲突拒绝策略，各组共享合并区域 0 和 False 保留修复。组合组调用 ToolManager.execute，按实际 SQLite 列名和记录数与导入回执核对。566 张 SQL 表中 258 张使用坐标列名。另有 8 张工作表经复查无非空值，保留原生访问，不生成 SQL 表。

## 读取边界

- 主、子 Agent 共用经导入取得的工作簿快照，reset 清空。调用 read_range 时填写 workbook_id、原始 sheet 名和 region，例如 B2:D8。一次最多 200 格，按原位置返回空值、公式文本和相交的合并范围。快照保存在内存，每次读取重新解析，不执行公式重算。
- 对 574 张表逐张调用 read_range 读取 A1:C3，574 次成功。该检查只验证入口可用。错列、重复列名、稀疏行、零值和公式等内容用合成样例做回归；未逐格证明公开数据集的语义正确性。
- 直接调用 ExcelImporter.import_excel 时默认仍严格。需要与 Harness 相同的投影可传 unique=True, adaptive=True。重复字段按序加后缀并避开已有名称。表头不确定时以 col_N 表示原始列位置，SQL 跳过空行，行号不能直接视作 Excel 行号。
- 普通业务样例的四张表保留中文表头，记录数分别为学生信息 30、校赛获奖 15、省赛获奖 10、外部获奖 6。

## 剩余 P0

1. Workbook Writer 在副本中按坐标写入，检查目标值、公式、样式、非目标区域以及数据验证扩展。
2. Benchmark Adapter 隔离参考答案，处理两类文件命名和 42930 编号异常，接入重算及官方评分。当前没有端到端 Pass@1 结果。

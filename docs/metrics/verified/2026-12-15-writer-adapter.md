# Verified 400 写入工具与评分适配器

## 写入工具

import_excel 返回 wb1 等会话内 ID。write_workbook 从该快照创建副本，使用新的 .xlsx 路径。示例参数如下。

```json
{
  "workbook_id": "wb1",
  "file_path": "result.xlsx",
  "edits": [
    {"sheet":"Sheet1","region":"C2:C10","kind":"formula","value":"=A2*$B$1"},
    {"sheet":"Sheet1","region":"D2","kind":"text","value":"001"}
  ]
}
```

kind 支持 text、number、boolean、formula 和 clear，value 一律使用字符串，清空传空串。矩形区域重复填同一值，公式按左上角相对平移。一次最多 50,000 格。继续编辑时用返回的新 ID。合并区域只写锚点，禁止重叠编辑、覆盖输入路径。已有目标按权限钩子确认覆盖。不与 CSV 的 --outputs 合用。

临时副本回读对比内存中编辑后的单元格值、类型、数字格式、工作表顺序和合并范围。未全面验证图表、形状、条件格式和所有 Excel 扩展。输入含不支持的扩展时可能拒绝保存。公式写入不等于计算，打开或重算前请检查公式及外部引用。

## 复现

```powershell
.\.venv\Scripts\python -m pip install -e ".[dev,benchmark]"
.\.venv\Scripts\python -m benchmarks.verified
.\.venv\Scripts\python -m benchmarks.probes.probe_writer
```

第一条安装可选依赖。默认适配器只校验输入配对并加载 [SpreadsheetBench V1 官方比较器](https://github.com/RUCKBReasoning/SpreadsheetBench/blob/main/evaluation/evaluation.py)，本地缓存按 SHA-256 验证。写入探测将测试文本写到第一张工作表报告的末行下一行 A 列，独立重开检查值并核对源文件字节。明细在 benchmarks/datasets/verified/writer.json。

以下为可选的付费模型运行示例，以及复用保存产物的离线评分示例。

```powershell
.\.venv\Scripts\python -m benchmarks.verified --live 22-47 28-7 51-12
.\.venv\Scripts\python -m benchmarks.verified --score benchmarks/results/verified-具体时间戳 --excel
```

--live 使用本地 .env 与现有 DeepSeek 评测客户端。按题复制输入、隔离数据库与记忆，向模型传入题意和工作路径。工具只允许导入指定输入及写入指定结果，模拟授权，禁用 CSV、委派和人工问答。评测使用专用提示和 20 轮上限。工具路径限制不构成操作系统沙箱。不要把参考答案作为模型输入。

--excel 仅在装有 Excel 的隔离 Windows 环境中对可信工作簿使用。重算预测和参考文件的临时副本，禁用宏、事件和链接更新，拒绝部分外部内容。未启用时含公式的工作簿返回 needs_recalculation。比较器使用 answer_position，未限定工作表时取参考首表，按目标值评分，不评价全部格式。42930 标准答案文件名不一致，返回 unverified_pair。未解析、缺文件和失败均不计成功，分母保留全部所选 ID。局部任务的比值不能代表完整排行榜成绩。

## 2026-12-15 验证

- 400 道题均发现唯一输入与参考文件。首次写入探测 342/400，修正数组公式对象比较、允许原浮点值 4 ULP 以内的舍入后为 378/400（94.50%）。17 份回读不一致、4 份数据验证扩展告警、1 份目标位于合并区域非锚点，均拦截。这是特定位置的副本写入检查，不评估题意。
- 合成公式对照中，Excel 16.0 重算后正确倍数通过，错误倍数失败。真实题 22-47、28-7、51-12 的参考文件自比通过，未修改输入与参考比较失败。
- 未调用付费模型，未测官方任务成功率。后续优先处理空字符串与空白区分、无损保留扩展、配对异常复核。

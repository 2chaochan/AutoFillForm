# AutoFillForm

[评测报告索引](docs/metrics/README.md) · [复现实验](benchmarks/README.md) · [修改日志](CHANGELOG.md)

在 [SpreadsheetBench Verified 固定 50 题复测](docs/metrics/verified/target-retest.md)中，49 题生成 XLSX，21 题通过（42%）。与[初始基线](docs/metrics/verified/2026-12-16-baseline.md)相比，通过率提高 8 个百分点，累计输入 Token 减少 25.8%。这是开发集单轮成绩，未测量 400 题全量表现。

面向 Excel 数据整理的命令行 Agent Harness。模型通过 OpenAI 兼容接口选择工具，Harness 负责执行工具、交互权限确认、上下文压缩、任务清单和跨会话记忆。

保留原有 Agent Loop、技能加载和子 Agent 能力，使用 Python 包组织源码。项目原注释引用了 learn-claude-code 的教学模式；初始交付目录没有上游 Git 历史，无法据此确认上游版本或具体改动关系。

## 快速开始

要求 Python 3.10+。在项目目录运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

在 `.env` 填写服务端密钥、接口地址和实际可用的模型名称：

```dotenv
FILL_AGENT_API_KEY=你的密钥
FILL_AGENT_BASE_URL=https://你的服务地址/v1
FILL_AGENT_MODEL=你的支持工具调用的模型
```

启动：

```powershell
.\.venv\Scripts\python -m fill_agent
```

激活虚拟环境后也可以用 `fill-agent` 或 `python main.py`。运行依赖统一定义在 `pyproject.toml`；旧的 `pip install -r requirements.txt` 仍可用。Linux/macOS 使用 `.venv/bin/python`，复制配置使用 `cp .env.example .env`。

## 配置与数据

环境变量以 `FILL_AGENT_` 开头，优先于 `.env`。默认读取当前工作目录的 `.env`，可通过 `--env-file /path/to/config.env` 指定。完整示例见 [.env.example](.env.example)。启动时检查密钥占位符、URL、模型、正整数参数和技能目录；错误会以退出码 2 结束。

| 配置项 | 默认值 | 用途 |
| --- | --- | --- |
| `API_KEY` | 空 | 必填；本地无鉴权服务可填服务允许的非空占位值 |
| `BASE_URL` | `https://api.openai.com/v1` | OpenAI 兼容接口 |
| `MODEL` | `Qwen/Qwen2.5-72B-Instruct` | 按服务端支持情况修改 |
| `DB_PATH` | `fill_agent.db` | SQLite 数据库 |
| `MEMORY_DIR` | `.memory` | 跨会话记忆 |
| `SKILLS_DIR` | 包内 `skills/` | 可覆盖为自定义技能目录 |
| `MAX_ITERATIONS` | `80` | 主 Agent 迭代上限 |
| `SUBAGENT_MAX_ITERATIONS` | `30` | 子 Agent 迭代上限 |

表中键都需要添加 `FILL_AGENT_` 前缀。配置对象是不可变的，密钥不出现在其 `repr` 中。

数据库、记忆目录、输入和导出文件的相对路径以**启动时的工作目录**为基准；内置技能路径以安装包为基准。现有根目录的数据库、Excel、CSV 与 `.memory/` 保留原位，避免切换到空数据库或丢失原有记忆。这些用户数据以及 `.env`、虚拟环境、构建产物已加入 `.gitignore`，新增提交时不会默认纳入源码。已有 Git 跟踪文件仍需另行处理。

## 使用

```text
你: 导入 G:/data/获奖统计.xlsx，查询电信学部的姓名和学号
你: 把刚才的结果导出到 G:/output/获奖名单.csv
```

导入、导出和覆盖文件会请求交互确认。字段不明确时，模型可调用 `ask_user`。查询和导出在 SQLite 执行层强制只读；Excel 导入使用独立写入路径。

Excel 导入以每个 Sheet 为事务单位：替换表、写入数据和更新元数据共同提交，失败则保留旧数据。导入工具为重复字段添加唯一后缀，表头不确定时使用位置列名。系统保留表名和同一工作簿中的表名冲突会明确报告；其他 Sheet 可继续导入。

| 命令 | 行为 |
| --- | --- |
| `quit` / `exit` / `退出` | 结束程序 |
| `reset` / `重置` | 清空对话历史，保留磁盘记忆 |
| `memory` / `记忆` | 查看记忆索引 |
| `skills` / `技能` | 查看可用技能 |

## 目录

```text
fill_agent/
  __main__.py          # python -m fill_agent
  cli.py               # 参数、配置加载和交互循环
  config.py            # Settings 与配置校验
  prompts.py           # 填表业务提示词
  agent.py             # 主 Agent Loop
  execution_guard.py   # 循环检测、执行预算和交付预留
  model_view.py        # 模型侧工具筛选与说明精简
  hooks.py             # 实例级 Hook 注册与交互权限检查
  security.py          # SQL 提前检查
  database.py          # SQLite 只读执行约束
  tools.py             # 工具 Schema、注册和分发
  tool_arguments.py    # 主/子 Agent 共用的参数解析与结构校验
  subagent.py          # 子任务循环与受限工具
  llm_client.py        # OpenAI 兼容客户端
  context_compact.py   # 上下文压缩
  excel_importer.py    # Excel 导入
  workbook_reader.py   # 工作簿快照与坐标读取
  workbook_writer.py   # 副本写入和回读验证
  workbook_guards.py   # 写入区域与公式静态校验
  workbook_rows.py     # 区域内去空行、去重与重排
  verification.py      # 交付约束和修复预算
  metadata.py          # 表元数据
  memory.py            # 跨会话记忆
  skill_loader.py      # 技能目录与正文加载
  skills/              # 随安装包发布的 Markdown 技能
main.py                # 兼容旧命令行入口
pyproject.toml         # 包信息、依赖、开发工具配置
requirements.txt       # 兼容旧安装方式
.env.example           # 配置模板
tests/                # 无需密钥的回归测试
benchmarks/           # 模型评测、评分及 probes 离线探测
docs/metrics/          # 报告和脱敏指标，verified/ 存放公开集结果
docs/learning-notes/   # 模块学习笔记
local/                 # 本地输出和日志，不进入 Git
.github/workflows/     # Windows/Linux 自动检查
```

内部模块使用 `fill_agent.*` 导入，旧的 `from agent import FillAgent` 需改成 `from fill_agent.agent import FillAgent`。`main.py` 兼容的是启动命令。

## XLSX 交付与执行预算

用 `python -m fill_agent --outputs outputs.json` 为首次任务指定输出文件。下面的约束要求精确写入 D2:D69，且每格均为公式。

```json
{
  "result.xlsx": {
    "targets": [{"sheet": "Sheet1", "region": "D2:D69"}],
    "checks": [{"sheet": "Sheet1", "region": "D2:D69", "op": "formula"}]
  }
}
```

只知道输出路径时可用 `{"result.xlsx": {}}`。工具自报的范围允许局部写入，调用方指定的范围仍需完整覆盖。写入器在发布副本前检查公式引用、区域和回读一致性。公式计算结果需要另行重算验证。详见[执行预算、上下文压缩与 XLSX 规则](docs/execution-guard.md)。

## CSV 交付验证

单表和合并导出默认在替换目标文件前检查列名、行宽与记录数。使用 `python -m fill_agent --outputs outputs.json` 可为首个任务指定文件、字段顺序和可选行数。验证失败会反馈给模型，默认允许两次修复。参见[验收约束示例、修复流程与三组实测](docs/metrics/2026-12-13-verification.md)。

## 开发检查

```powershell
.\.venv\Scripts\python -m ruff check .
.\.venv\Scripts\python -m ruff format --check .
.\.venv\Scripts\python -m pytest
.\.venv\Scripts\python -m build
```

测试用临时目录和模型替身，覆盖配置、导入查询导出、只读限制、Hook 隔离、子 Agent 权限、技能定位和记忆恢复，不访问外部模型，也不改动现有数据。CI 配置覆盖 Windows/Linux 与 Python 3.10/3.12；远端执行结果以实际 CI 为准。

进一步说明：[主循环优化与消融实验](docs/metrics/2026-12-13-harness-ablation.md)、[项目指标实测](docs/metrics/2026-11-26-metrics.md)、[评测复现方法](benchmarks/README.md)、[模块学习笔记](docs/learning-notes/README.md)、[修改日志](CHANGELOG.md)、[架构](docs/architecture.md)、[开发约定](docs/development.md)、[首次工程化整理与验证](docs/engineering.md)。

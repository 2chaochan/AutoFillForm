"""工具注册、JSON Schema 和执行分发；数据操作交给导入器与只读连接。"""

import sqlite3
from io import BytesIO
from pathlib import Path
from typing import Dict, List

from . import workbook_writer
from .config import SUBAGENT_MAX_ITERATIONS
from .database import connect_readonly
from .excel_importer import ExcelImporter
from .metadata import MetadataManager
from .tool_arguments import ToolArgumentsError, validate_tool_arguments
from .verification import Delivery, InvalidExport
from .workbook_reader import WorkbookReader

# ===== 工具 JSON Schema 定义 =====
# 遵循 OpenAI Function Calling 格式
# LLM 根据这些 schema 决定调用哪个工具、传什么参数

TOOL_SCHEMAS: List[Dict] = [
    workbook_writer.SCHEMA,
    {
        "type": "function",
        "function": {
            "name": "read_range",
            "description": "按 import_excel 返回的工作簿 ID 和原始 Sheet 名读取 A1 区域（如 B2:D8，最多200格），保留空位、公式和合并范围。",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {k: {"type": "string"} for k in ("workbook_id", "sheet", "region")},
                "required": ["workbook_id", "sheet", "region"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "import_excel",
            "description": "将Excel文件导入数据库。支持多Sheet工作簿，自动处理合并单元格和表头识别。返回导入的表名和字段信息。",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "Excel文件的完整路径，例如 C:/data/example.xlsx",
                    }
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tables",
            "description": "列出数据库中所有表的名称、字段和数据行数。用于了解数据库中有哪些数据表可供查询。",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_sql",
            "description": "执行SQL SELECT查询并返回结果。仅允许SELECT语句，不能修改数据。结果最多显示50行，如需全部数据请使用export_result导出。",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "sql": {
                        "type": "string",
                        "description": "要执行的SQL SELECT查询语句",
                    }
                },
                "required": ["sql"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_result",
            "description": "将SQL查询结果导出为CSV文件。会执行指定的SQL查询并将全部结果保存到文件。",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "sql": {
                        "type": "string",
                        "description": "要导出结果的SQL SELECT查询语句",
                    },
                    "file_path": {
                        "type": "string",
                        "description": "导出文件的完整路径，例如 C:/output/result.csv",
                    },
                },
                "required": ["sql", "file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_merged",
            "description": "将多个表的查询结果合并导出为一个CSV文件，每行自动添加竞赛名称列。输出字段顺序固定，保证与用户需求一致。当用户选择合并导出时使用此工具。",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "tables_queries": {
                        "type": "array",
                        "description": "每个表的查询配置列表",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "table_name": {
                                    "type": "string",
                                    "description": "表名（也是竞赛名称列的值）",
                                },
                                "sql": {
                                    "type": "string",
                                    "description": "该表的SELECT查询语句。必须用AS别名将字段名统一为output_fields中的名称。表里有该字段但名字不同的，用AS重命名（如`项目名称` AS `项目`）。表里没有该字段的，用NULL AS占位（如NULL AS `项目`）。",
                                },
                            },
                            "required": ["table_name", "sql"],
                        },
                    },
                    "output_fields": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": '用户要求的输出字段顺序，如 ["获奖学生", "项目", "指导老师", "学号", "年级"]',
                    },
                    "file_path": {
                        "type": "string",
                        "description": "导出文件的完整路径，例如 C:/output/result.csv",
                    },
                },
                "required": ["tables_queries", "output_fields", "file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_user",
            "description": "向用户提问以获取必要的信息或确认。当用户的请求不够明确、需要补充信息时使用。",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "要向用户提出的问题",
                    }
                },
                "required": ["question"],
            },
        },
    },
    # 让 Agent 先列出步骤清单，再逐步执行
    # 每完成一步更新状态，避免 LLM 中途跑偏
    {
        "type": "function",
        "function": {
            "name": "todo_write",
            "description": (
                "更新任务清单。在执行多步骤任务前（如导入多个Excel、逐表查询后合并导出），"
                "先用此工具列出所有步骤并标记状态。每完成一步更新对应步骤的状态为completed。"
                "状态说明：pending=待执行，in_progress=正在执行，completed=已完成。"
                "单步骤任务无需使用此工具。"
            ),
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "todos": {
                        "type": "array",
                        "description": "任务清单列表，包含所有步骤及其当前状态",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "content": {
                                    "type": "string",
                                    "description": "任务步骤的描述，如：导入学生信息Excel文件",
                                },
                                "status": {
                                    "type": "string",
                                    "enum": ["pending", "in_progress", "completed"],
                                    "description": "该步骤的当前状态：pending(待执行)、in_progress(正在执行)、completed(已完成)",
                                },
                            },
                            "required": ["content", "status"],
                        },
                    }
                },
                "required": ["todos"],
            },
        },
    },
    # Agent 按需加载技能全文，启动时只注入技能目录（便宜），用到时才加载全文（贵）
    {
        "type": "function",
        "function": {
            "name": "load_skill",
            "description": (
                "加载技能的完整内容。当需要详细的操作指南（如SQL编写规则、导出规则、合并导出规则）时，"
                "先查看系统提示中的技能目录了解有哪些技能可用，然后调用此工具加载对应技能的全文。"
                "技能全文包含详细的操作步骤、示例和注意事项。"
            ),
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "skill_name": {
                        "type": "string",
                        "description": "要加载的技能名称，如 sql_guide、export_guide、import_guide、merge_guide",
                    }
                },
                "required": ["skill_name"],
            },
        },
    },
    # 主Agent派生子Agent处理复杂子任务，子Agent有独立的对话上下文
    # 子Agent的工具集更小（不含task工具，防止递归），30轮安全限制
    {
        "type": "function",
        "function": {
            "name": "task",
            "description": (
                "派生子Agent处理复杂子任务。子Agent有独立的对话上下文，完成后只返回最终摘要。"
                "适合需要多步SQL调试的复杂查询任务。子Agent的中间对话历史不会污染主Agent的上下文。"
                "使用场景：某个表的查询需要多次调试SQL、字段映射复杂、需要独立分析的子任务。"
                "不要对简单任务使用此工具，直接用execute_sql等工具处理。"
            ),
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "子任务的详细描述，包括要查询的表名、需要的字段、查询条件、导出要求等。描述越详细，子Agent执行效果越好。",
                    }
                },
                "required": ["description"],
            },
        },
    },
]


# ===== SQL 安全检查已移至 agent.py =====
# _is_safe_sql 仅在 agent.py 的 permission_hook 中调用，tools.py 内部不使用
# 集中检查所有执行 SQL 的工具，tools.py 内部不再重复检查

# 子Agent不可用的工具列表（防止递归派生 + 避免不必要的高级功能）
# restricted=True 的 ToolManager 会过滤掉这些工具
_RESTRICTED_TOOLS = ["task", "load_skill", "todo_write"]


class ToolManager:
    """
    工具管理器：统一管理所有工具的定义和执行。

    Agent Loop 通过 execute() 方法调用工具，
    通过 schemas 属性获取工具定义传给 LLM。

    Phase 2 新增参数：
    - llm_client:  LLMClient 实例，task 工具创建子Agent时需要
    - skill_loader: SkillLoader 实例，load_skill 工具加载技能时需要
    - restricted:   是否为受限模式（子Agent用），过滤掉 task/load_skill/todo_write 工具
    """

    def __init__(
        self,
        db_path: str,
        llm_client=None,
        skill_loader=None,
        restricted: bool = False,
        subagent_max_iterations: int = SUBAGENT_MAX_ITERATIONS,
        reader=None,
    ):
        """
        初始化工具管理器。

        Args:
            db_path:     SQLite 数据库文件路径
            llm_client:  LLMClient 实例（task 工具创建子Agent时需要，Phase 2 新增）
            skill_loader: SkillLoader 实例（load_skill 工具加载技能时需要，Phase 2 新增）
            restricted:  是否为受限模式（子Agent用，过滤掉 task/load_skill/todo_write，Phase 2 新增）
        """
        self.reader = reader or WorkbookReader()
        self.delivery = Delivery()
        self.db_path = db_path
        self.subagent_max_iterations = subagent_max_iterations
        self.llm_client = llm_client
        self.skill_loader = skill_loader

        # 任务清单状态（对应 s05 TodoWrite）
        # Agent 通过 todo_write 工具更新此列表，run() 中的 nag 计数器会读取它
        self._todo_list: List[Dict] = []

        # 工具名 -> 处理函数的映射，所有工具函数的入参，全部来自大模型 Function‑Calling 的输出，不是我们代码手动填的
        self._handlers = {
            "import_excel": self._tool_import_excel,
            "read_range": self.reader.read,
            "write_workbook": lambda **args: workbook_writer.write(
                self.reader, self.delivery, **args
            ),
            "list_tables": self._tool_list_tables,
            "execute_sql": self._tool_execute_sql,
            "export_result": self._tool_export_result,
            "export_merged": self._tool_export_merged,
            "ask_user": self._tool_ask_user,
            "todo_write": self._tool_todo_write,
            "load_skill": self._tool_load_skill,
            "task": self._tool_task,
        }

        # 子Agent使用受限模式，移除 task/load_skill/todo_write 工具
        # task 工具移除：防止子Agent递归派生子Agent
        # load_skill 移除：子Agent不需要技能加载，保持简单
        # todo_write 移除：子Agent处理单一任务，不需要任务清单
        if restricted:
            for tool_name in _RESTRICTED_TOOLS:
                self._handlers.pop(tool_name, None)

        # 构建 schema 列表（受限模式下过滤掉不可用的工具）
        if restricted:
            self.schemas = [
                s for s in TOOL_SCHEMAS if s["function"]["name"] not in _RESTRICTED_TOOLS
            ]
        else:
            self.schemas = TOOL_SCHEMAS

    def execute(self, name: str, arguments: Dict) -> str:
        """
        执行指定工具，返回结果字符串。

        所有异常在此捕获，返回错误信息字符串（而非抛出异常），
        这样 LLM 可以看到错误并决定如何处理（如重试或换一种方式）。

        Args:
            name:      工具名称
            arguments: 工具参数字典

        Returns:
            工具执行结果（字符串），一定是字符串
        """
        handler = self._handlers.get(name)
        if not handler:
            return f"错误: 未知工具 '{name}'，可用工具: {list(self._handlers.keys())}"

        try:
            validate_tool_arguments(name, arguments, self.schemas)
            if self.delivery.stopped:
                return "任务已停止，需用户确认。"
            if name in ("export_result", "export_merged"):
                try:
                    return handler(**arguments)
                except (sqlite3.Error, OSError) as exc:
                    return self.delivery.reject(
                        Path(arguments["file_path"]).absolute(),
                        InvalidExport("EXPORT_QUERY", "检查表名、字段和查询。", reason=str(exc)),
                    )
            return handler(**arguments)
        except ToolArgumentsError as e:
            return str(e)
        except TypeError as e:
            return f"错误: 工具参数不匹配 - {e}"
        except Exception as e:
            return f"错误: 工具执行失败 - {e}"

    # 工具实现：所有工具函数的入参，全部来自大模型 Function‑Calling 的输出，不是我们代码手动填的

    def _tool_import_excel(self, file_path: str) -> str:
        """
        工具：导入 Excel 文件到数据库。

        调用 ExcelImporter 完成实际导入，将结构化结果格式化为LLM 可读的文本。
        """
        importer = ExcelImporter(self.db_path)
        data = Path(file_path).read_bytes()
        result = importer.import_excel(
            file_path, unique=True, adaptive=True, snapshot=BytesIO(data)
        )
        if not result.get("sheets"):
            return f"导入失败: {result.get('error', '无工作表')}"
        self.reader.sources.add(Path(file_path).resolve())
        key = self.reader.register(data)
        lines = [f"工作簿 {key}，可用 read_range 读取原始区域。SQL 表数量: {len(result['tables'])}"]
        for table in result["tables"]:
            lines.append(f"\n表名: {table['table_name']}")
            lines.append(f"  原始Sheet名: {table['original_sheet_name']}")
            lines.append(f"  字段: {', '.join(table['columns'])}")
            if not table["header_row"]:
                lines.append("  坐标模式，col_N 对应第 N 列，含原始首行，跳过空行。")
            elif table["source_headers"] != table["columns"]:
                lines.append(
                    f"  第{table['header_row']}行原始表头（按列）: {table['source_headers']}"
                )
            lines.append(f"  数据行数: {table['row_count']}")

        if result["skipped_sheets"]:
            lines.append(f"\n跳过的Sheet: {', '.join(result['skipped_sheets'])}")

        return "\n".join(lines)

    def _tool_list_tables(self) -> str:
        """
        工具：列出数据库中所有表及字段信息。

        调用 MetadataManager 获取所有表元数据，格式化为
        LLM 可读的文本。LLM 根据这些信息语义判断哪些表相关。
        """
        manager = MetadataManager(self.db_path)
        tables = manager.list_all_tables()

        if not tables:
            return "数据库中暂无表。请先使用 import_excel 工具导入Excel文件。"

        lines = [f"数据库中共有 {len(tables)} 个表："]
        for table in tables:
            lines.append(f"\n表名: {table['table_name']}")
            lines.append(f"  原始Sheet名: {table['original_sheet_name']}")
            lines.append(f"  字段: {', '.join(table['columns'])}")
            lines.append(f"  数据行数: {table['row_count']}")

        return "\n".join(lines)

    def _tool_execute_sql(self, sql: str) -> str:
        """
        工具：执行 SQL SELECT 查询。

        安全检查 -> 执行查询 -> 格式化结果（最多 50 行）。
        大量数据时提示 LLM 使用 export_result 导出。
        """

        conn = connect_readonly(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(sql)
            columns = [desc[0] for desc in cursor.description]

            # 一次性拿到所有数据值，rows是一个元组列表，每个元组对应一行数据，元组里的每一项对应一列的值，没有列名
            rows = cursor.fetchall()
        except sqlite3.Error as e:
            return f"SQL执行错误: {e}"
        finally:
            conn.close()

        if not rows:
            return "查询结果为空。"

        MAX_DISPLAY = 3
        lines = [f"查询结果（共 {len(rows)} 行，显示前 {min(len(rows), MAX_DISPLAY)} 行）："]
        lines.append(" | ".join(columns))
        lines.append("-" * 40)
        for row in rows[:MAX_DISPLAY]:
            lines.append(" | ".join((str(v) if v is not None else "") for v in row))

        if len(rows) > MAX_DISPLAY:
            lines.append(
                f"\n... 还有 {len(rows) - MAX_DISPLAY} 行未显示。"
                f"如需全部数据，请使用 export_result 工具导出。"
            )
        return "\n".join(lines)

    def _tool_export_result(self, sql: str, file_path: str) -> str:
        """
        工具：将 SQL 查询结果导出为 CSV 文件。

        安全检查 -> 执行查询 -> 写入 CSV（UTF-8-BOM 编码，
        兼容 Excel 直接打开中文不乱码）。
        """

        conn = connect_readonly(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(sql)
            columns = [desc[0] for desc in cursor.description]
            # 一次性拿到所有数据值，rows是一个元组列表，每个元组对应一行数据，元组里的每一项对应一列的值，没有列名
            rows = cursor.fetchall()
        finally:
            conn.close()

        error = self.delivery.publish(file_path, columns, rows)
        if error:
            return error
        return f"已导出 {len(rows)} 行数据到 {file_path}"

    def _tool_ask_user(self, question: str) -> str:
        """
        工具：向用户提问。
        question 这个入参是大模型输出出来的问题，LLM 需要用户回答时调用此工具。

        当 LLM 需要补充信息时调用此工具。
        通过 input() 获取用户回答，将回答返回给 LLM。
        """
        print(f"\n[Agent提问] {question}")
        response = input("你的回答: ").strip()
        return response if response else "用户未输入内容"

    def _tool_export_merged(
        self, tables_queries: List[Dict], output_fields: List[str], file_path: str
    ) -> str:
        """
        工具：将多个表的查询结果合并导出为一个CSV文件。
        LLM在SQL中用AS别名将字段名统一为output_fields中的名称。
        缺失字段用NULL AS 字段名 占位。

        Args:
            tables_queries: 每个表的查询配置列表，每项是一个字典，包含:
                - table_name: 表名（字符串），也是"竞赛名称"列的值，标记每行数据来自哪个表
                - sql: 该表的SELECT查询语句（字符串），必须用AS别名将字段名统一为output_fields中的名称
            output_fields: 用户要求的输出字段顺序（字符串列表），如 ["获奖学生", "项目", "指导老师", "学号", "年级"]
                决定CSV的列表头顺序，每个表的SQL返回的列名（AS别名后）必须与此列表对应
            file_path: 导出CSV文件的完整路径（字符串），如 "C:/output/result.csv"

        Returns:
            成功时返回 "已合并导出 N 行数据到 {file_path}"（字符串），N为所有表合计的行数
            失败时返回错误信息字符串，如 "表 {table_name} 查询失败: {错误详情}"
        """
        sources = []
        all_rows = []
        for item in tables_queries:
            table_name = item["table_name"]
            sql = item["sql"]

            conn = connect_readonly(self.db_path)
            try:
                cursor = conn.cursor()
                cursor.execute(sql)
                columns = [desc[0] for desc in cursor.description]

                rows = cursor.fetchall()
            finally:
                conn.close()
            sources.append(columns)

            # 构建列名到索引的映射（此时列名是AS别名后的统一名称）
            col_index = {col: i for i, col in enumerate(columns)}

            for row in rows:
                # 按 output_fields 顺序取值
                merged_row = []
                for field in output_fields:
                    if field in col_index:
                        val = row[col_index[field]]
                        merged_row.append(str(val) if val is not None else "")
                    else:
                        merged_row.append("")
                # 最前面加竞赛名称
                merged_row.insert(0, table_name)
                all_rows.append(merged_row)

        # 写入CSV
        header = ["竞赛名称"] + output_fields
        error = self.delivery.publish(file_path, header, all_rows, sources)
        if error:
            return error
        return f"已合并导出 {len(all_rows)} 行数据到 {file_path}"

    def _tool_todo_write(self, todos: List[Dict]) -> str:
        """
        工具：更新任务清单。

        Agent 在执行多步骤任务前调用此工具列出步骤清单，
        每完成一步更新状态。agent.py 中的 nag 计数器会检测
        Agent 是否长时间未更新清单，如果超过阈值会注入提醒。

        设计要点（与 s05 一致）：
        - todos 参数是完整的清单（不是增量更新），每次调用覆盖整个列表
        - 状态用 pending/in_progress/completed 三种
        - print 格式化清单给用户看（终端进度面板）
        - return 简短确认给 LLM 看（避免冗余信息回传）

        Args:
            todos: 任务清单列表，每项包含 content(描述) 和 status(状态)

        Returns:
            简短确认字符串（给 LLM 看）
        """
        self._todo_list = todos

        # 状态符号映射，让输出更直观
        status_marks = {
            "pending": "○",
            "in_progress": "◐",
            "completed": "●",
        }

        # 1. print 格式化清单 → 给用户看（终端进度面板）
        lines = ["\n## 任务清单"]
        for i, todo in enumerate(todos, 1):
            status = todo.get("status", "pending")
            content = todo.get("content", "")
            mark = status_marks.get(status, "○")
            lines.append(f"  {mark} {i}. {content} [{status}]")

        total = len(todos)
        completed = sum(1 for t in todos if t.get("status") == "completed")
        lines.append(f"\n进度: {completed}/{total} 已完成")
        print("\n".join(lines))

        # 2. return 简短确认 → 给 LLM 看
        return f"任务清单已更新，共 {total} 项，{completed} 项已完成。"

    def _tool_load_skill(self, skill_name: str) -> str:
        """
        工具：按需加载技能全文。即便他后面被L2上下文读过后压缩了，需要时再加载一次即可。
        关键理解：技能加载后的那几轮，LLM 已经"读完"并"吸收"了技能内容到后续的 reasoning 里。等它被 L2 替换掉的时候，LLM 已经在用它了。如果过了很多轮又需要，再调一次 load_skill 就行——这正是"按需加载"的含义。

        Agent 在需要详细操作指南时调用此工具。
        启动时系统提示中只注入了技能目录（名称+描述，约100 tokens/技能），
        调用此工具后加载完整技能内容（约2000 tokens/技能）。

        两层加载机制（与 s07 一致）：
        - 第一层：技能目录每轮注入 SYSTEM（便宜，约100 tokens/技能）
        - 第二层：技能全文按需加载（贵，约2000 tokens/技能），只有 LLM 主动调用时才花 token

        设计要点：
        - skill_loader 在 ToolManager.__init__ 时传入
        - 如果 skill_loader 未配置，返回提示信息
        - 返回的技能全文作为 tool_result 回传给 LLM，LLM 根据全文中的规则执行操作

        Args:
            skill_name: 技能名称（如 "sql_guide"、"export_guide"）

        Returns:
            技能全文文本，技能不存在时返回错误提示
        """
        if not self.skill_loader:
            return "错误: 技能加载器未配置，无法加载技能。"

        content = self.skill_loader.load_skill(skill_name)

        if content.startswith("错误:"):
            return content

        print(f"\n[Skill] 已加载技能: {skill_name} ({len(content)} 字符)")
        return content

    def _tool_task(self, description: str) -> str:
        """
        工具：派生子Agent处理复杂子任务。

        主Agent遇到需要多步SQL调试的复杂子任务时调用此工具。
        子Agent拥有独立的对话上下文，完成后只返回最终摘要。

        设计要点（与 s06 一致）：
        - 子Agent有独立的 messages 列表（上下文隔离）
        - 子Agent工具集更小（不含task/load_skill/todo_write，防止递归）
        - 30轮安全限制（防止无限循环）
        - 完成后只返回最终文本摘要，中间历史丢弃
        - 主Agent的上下文不被子任务的SQL调试细节污染

        子Agent的创建流程：
        1. 创建受限的 ToolManager（restricted=True，过滤掉 task/load_skill/todo_write）
        2. 创建 Subagent 实例（共享 LLM 客户端，传入受限工具集）
        3. 运行 Subagent，获取最终摘要
        4. 摘要作为 tool_result 回传给主Agent

        适合场景：
        - 某个表的查询需要多次调试SQL
        - 字段映射复杂，需要多次尝试
        - 需要独立分析的子任务

        Args:
            description: 子任务的详细描述，包括表名、字段、条件、导出要求等

        Returns:
            子Agent的最终文本摘要
        """
        if not self.llm_client:
            return "错误: LLM客户端未配置，无法创建子Agent。"

        # ---- 延迟导入，避免循环依赖 ----
        # subagent.py 的 Subagent 不需要导入 tools.py（接收预配置的 ToolManager）
        # 但 tools.py 的 _tool_task 需要导入 subagent.py 的 Subagent
        # 延迟导入（在方法内部 import）打破循环依赖
        from .subagent import Subagent

        # ---- 创建受限的 ToolManager（子Agent专用）----
        # restricted=True 过滤掉 task/load_skill/todo_write
        # 子Agent不需要 llm_client 和 skill_loader（它不创建子Agent，不加载技能）
        restricted_tools = ToolManager(
            self.db_path,
            restricted=True,
            reader=self.reader,
        )

        restricted_tools.delivery = self.delivery
        # ---- 创建子Agent ----
        # 共享 LLM 客户端（同一个 API 连接，不需要新建）
        # 传入受限工具集
        sub = Subagent(
            llm_client=self.llm_client,
            tool_manager=restricted_tools,
            max_iterations=self.subagent_max_iterations,
        )

        # ---- 运行子Agent ----
        # 子Agent完成后只返回最终文本摘要
        # 中间对话历史（messages）随 Subagent 实例销毁而丢弃
        # 主Agent的 self.messages 不受影响（上下文隔离）
        result = sub.run(description)

        return result

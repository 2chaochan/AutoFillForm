"""主循环的模型侧工具视图。执行和校验始终使用注册表原件。"""

from copy import deepcopy


def scoped_schemas(schemas, contracts, unavailable=()):
    """Only hide unavailable tools from the model. Execution still enforces permissions."""
    hidden = set(unavailable)
    if contracts and all(path.suffix.lower() == ".xlsx" for path in contracts):
        hidden.update({"export_result", "export_merged"})
    return [s for s in schemas if s["function"]["name"] not in hidden]


_DESCRIPTIONS = {
    "import_excel": "按完整路径导入 Excel 各 Sheet，返回表名及字段。",
    "list_tables": "列出表、字段和行数。",
    "execute_sql": "只读 SELECT，预览前 3 行。",
    "export_result": "执行 SELECT，全部结果导出到 CSV 完整路径。",
    "export_merged": (
        "多表 SELECT 合并为 CSV。首列竞赛名称自动取 table_name，禁止再列入 "
        "output_fields。其余列按该列表排序，SQL 用 AS 对齐，缺列经确认用 NULL AS。"
    ),
    "ask_user": "询问用户，澄清歧义或确认选择。",
    "todo_write": "多步任务先规划，每步更新完整清单，完成标 completed。",
    "load_skill": "按技能目录中的名称加载完整指南。",
    "task": "委托复杂子任务，仅返回摘要。提供表、字段、条件及输出要求。",
}


def compact_schemas(schemas):
    """仅缩短已知工具的说明，保留 JSON Schema 结构及扩展工具。"""

    def trim(node):
        node.pop("description", None)
        for child in node.get("properties", {}).values():
            trim(child)
        if "items" in node:
            trim(node["items"])

    view = deepcopy(schemas)
    for schema in view:
        fn = schema["function"]
        if fn["name"] in _DESCRIPTIONS:
            fn["description"] = _DESCRIPTIONS[fn["name"]]
            trim(fn["parameters"])
    return view

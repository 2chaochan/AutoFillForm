"""Verified edits of imported XLSX snapshots. Never open a source path for writing."""

import math
import os
import warnings
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.cell.rich_text import CellRichText
from openpyxl.formula.translate import Translator
from openpyxl.utils import range_boundaries
from openpyxl.worksheet.formula import ArrayFormula

from .verification import InvalidExport
from .workbook_guards import bounds, check_plan, checked_formula
from .workbook_rows import ROW_KINDS, repack

SCHEMA = {
    "type": "function",
    "function": {
        "name": "write_workbook",
        "description": (
            "从导入快照创建.xlsx副本，返回新工作簿ID。只提交需要修改的非重叠edits，勿重写原始数据。"
            "调用方约束中的targets须精确覆盖。工具参数targets可省略，提供时限定可写范围，允许局部写入。"
            "公式以=开头按相对引用填充，clear用空串，date用YYYY-MM-DD，百分比用小数。"
            "需变更数据时直接操作，勿仅写宏说明。行操作仅重排指定矩形并清尾，包含全部关联列，排除表头、公式与合并区。"
            "compact_rows的value为空串删除全空行或列字母删除该列空行，dedupe_rows按列字母去重保留首次，"
            "keep_rows按逗号分隔的原表绝对行号保留和排序，如5,3,7。"
        ),
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "workbook_id": {"type": "string"},
                "file_path": {"type": "string"},
                "targets": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"sheet": {"type": "string"}, "region": {"type": "string"}},
                        "required": ["sheet", "region"],
                    },
                },
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "sheet": {"type": "string"},
                            "region": {"type": "string"},
                            "kind": {
                                "type": "string",
                                "enum": [
                                    "text",
                                    "number",
                                    "boolean",
                                    "formula",
                                    "clear",
                                    "date",
                                    *ROW_KINDS,
                                ],
                            },
                            "value": {"type": "string"},
                        },
                        "required": ["sheet", "region", "kind", "value"],
                    },
                },
            },
            "required": ["workbook_id", "file_path", "edits"],
        },
    },
}


def convert(kind, value):
    if kind == "date":
        date = datetime.strptime(value, "%Y-%m-%d")
        if date.year < 1900 or date.date().isoformat() != value:
            raise ValueError("请提供 YYYY-MM-DD 格式的 Excel 日期")
        return date
    if kind == "number":
        n = float(value)
        if not math.isfinite(n):
            raise ValueError("无效数值")
        return n
    if kind == "boolean" and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    if kind == "clear" and not value:
        return None
    if kind == "text" and 0 < len(value) <= 32767:
        return value
    if kind == "formula" and value.startswith("=") and 1 < len(value) <= 8192:
        return value
    if kind == "text" and not value:
        raise ValueError("空文本不能作为写入值。清空请用 clear，保留原值请移除此项")
    raise ValueError("无效的单元格类型或值")


def apply_edits(book, edits, required=None, targets=None):
    notice = check_plan(edits, required, targets)
    count = 0
    for edit in edits:
        ws = book[edit["sheet"]]
        a, b, c, d = range_boundaries(edit["region"])
        count += (c - a + 1) * (d - b + 1)
        kind = edit["kind"]
        if kind in ROW_KINDS:
            repack(ws, edit["region"], kind, edit["value"])
            continue
        value = convert(kind, edit["value"])
        formula = Translator(value, origin=ws.cell(b, a).coordinate) if kind == "formula" else None
        for row in ws.iter_rows(min_row=b, max_row=d, min_col=a, max_col=c):
            for cell in row:
                if isinstance(cell, MergedCell):
                    raise ValueError(f"合并区域非锚点 {ws.title}!{cell.coordinate}")
                cell.value = (
                    checked_formula(formula.translate_formula(cell.coordinate), cell)
                    if formula
                    else value
                )
                if kind == "text":
                    cell.data_type = "s"
    if book.calculation:
        book.calculation.fullCalcOnLoad = True
    return count, notice


def same_value(left, right):
    if isinstance(left, ArrayFormula):
        return isinstance(right, ArrayFormula) and (left.ref, left.text) == (right.ref, right.text)
    if isinstance(left, float) and type(right) in (float, int):
        return abs(left - right) <= 4 * math.ulp(left)
    return left == right


def verify(book, data):
    other = load_workbook(BytesIO(data))
    try:
        if book.sheetnames != other.sheetnames:
            raise ValueError("工作表发生变化")
        for ws in book.worksheets:
            saved = other[ws.title]
            if ws.merged_cells != saved.merged_cells:
                raise ValueError("合并区域发生变化")
            for cell in ws._cells.values():
                if isinstance(cell, MergedCell):
                    continue
                copy = saved[cell.coordinate]
                if (
                    not same_value(cell.value, copy.value)
                    or cell.number_format != copy.number_format
                    or (cell.value is not None and cell.data_type != copy.data_type)
                ):
                    raise ValueError(f"回读不一致 {ws.title}!{cell.coordinate}")
    finally:
        other.close()


def write(reader, delivery, workbook_id, file_path, edits, targets=None):
    path = Path(os.path.abspath(file_path))
    temp = None
    try:
        if path.suffix.lower() != ".xlsx" or path.resolve() in reader.sources or path.is_symlink():
            raise ValueError("请指定独立的 .xlsx 输出路径")
        if delivery.contracts and path not in delivery.contracts:
            raise ValueError("仅允许约定的 XLSX 目标")
        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)
            book = load_workbook(BytesIO(reader.snapshots[workbook_id]))
            try:
                contract = delivery.contracts.get(path, {})
                checks = contract.get("checks", [])
                before = {
                    i: region_content(book, rule)
                    for i, rule in enumerate(checks)
                    if rule["op"] == "changed"
                }
                count, notice = apply_edits(book, edits, contract.get("targets"), targets)
                check_result(book, checks, before)
                with NamedTemporaryFile(dir=path.parent, suffix=".xlsx", delete=False) as stream:
                    temp = Path(stream.name)
                # Plain "" is otherwise serialized as a blank cell. Restore the
                # expected plain strings before independent readback comparison.
                empty = [
                    cell
                    for ws in book.worksheets
                    for cell in ws._cells.values()
                    if cell.value == ""
                ]
                for cell in empty:
                    cell.value = CellRichText([""])
                book.save(temp)
                for cell in empty:
                    cell.value = ""
                data = temp.read_bytes()
                verify(book, data)
            finally:
                book.close()
        os.replace(temp, path)
        delivery.pending.discard(path)
        key = reader.register(data)
        return f"已写入 {count} 格到 {path}，新工作簿 {key}{notice}"
    except InvalidExport as exc:
        return delivery.reject(path, exc)
    except Exception as exc:
        return delivery.reject(
            path, InvalidExport("WORKBOOK_WRITE", "检查区域、值与输出路径。", reason=str(exc))
        )
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def validate_checks(checks):
    if not isinstance(checks, list):
        raise ValueError("checks 必须为列表")
    for rule in checks:
        if (
            not isinstance(rule, dict)
            or not isinstance(rule.get("sheet"), str)
            or not rule["sheet"]
        ):
            raise ValueError("检查规则需指定 sheet")
        op = rule.get("op")
        fields = {"sheet", "region", "op"}
        if op in ("sum", "equals", "count"):
            fields.add("expected")
        if (
            op
            not in (
                "sum",
                "equals",
                "count",
                "unique",
                "required",
                "formula",
                "date",
                "number",
                "ratio",
                "changed",
            )
            or set(rule) != fields
        ):
            raise ValueError("不支持的 XLSX 检查规则")
        a, b, c, d = bounds(rule["region"])
        if (c - a + 1) * (d - b + 1) > 50000:
            raise ValueError("检查范围无效")
        if op == "equals" and (a != c or b != d):
            raise ValueError("equals 只支持单元格")
        if op == "sum" and type(rule["expected"]) not in (int, float):
            raise ValueError("sum 需给出数值")
        if op == "count" and (type(rule["expected"]) is not int or rule["expected"] < 0):
            raise ValueError("count 需给出非负整数")


def region_cells(book, rule):
    a, b, c, d = bounds(rule["region"])
    return [
        cell
        for row in book[rule["sheet"]].iter_rows(min_row=b, max_row=d, min_col=a, max_col=c)
        for cell in row
    ]


def region_content(book, rule):
    return [(cell.data_type, cell.value) for cell in region_cells(book, rule)]


def check_result(book, checks, before):
    for i, rule in enumerate(checks):
        op = rule["op"]
        if op == "changed":
            if before[i] == region_content(book, rule):
                raise InvalidExport(
                    "WORKBOOK_CONSTRAINT", "目标区域内容未变，请核对工作表和实际操作。", rule=rule
                )
            continue
        cells = region_cells(book, rule)
        values = [cell.value for cell in cells]
        filled = [v for v in values if v is not None and str(v).strip()]
        expected = rule.get("expected")
        if op == "required":
            ok = len(filled) == len(values)
        elif op == "unique":
            ok = len(set(filled)) == len(filled)
        elif op == "count":
            ok = len(filled) == expected
        elif op == "equals":
            ok = values[0] == expected and isinstance(values[0], bool) == isinstance(expected, bool)
        elif op == "date":
            ok = all(cell.data_type == "d" and isinstance(cell.value, datetime) for cell in cells)
        elif op in ("number", "ratio"):
            ok = all(type(v) in (float, int) and (op == "number" or 0 <= v <= 1) for v in values)
        elif op == "formula":
            ok = all(
                cell.data_type == "f" and "#REF!" not in str(cell.value).upper() for cell in cells
            )
        else:
            ok = all(type(v) in (float, int) for v in filled) and math.isclose(
                math.fsum(filled), expected, rel_tol=1e-12, abs_tol=1e-9
            )
        if not ok:
            raise InvalidExport(
                "WORKBOOK_CONSTRAINT", "请依据源数据检查区域、筛选与计算，禁止伪造值。", rule=rule
            )

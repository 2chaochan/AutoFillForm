"""Verified edits of imported XLSX snapshots. Never open a source path for writing."""

import math
import os
import warnings
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.formula.translate import Translator
from openpyxl.utils import range_boundaries
from openpyxl.worksheet.formula import ArrayFormula

from .verification import InvalidExport

SCHEMA = {
    "type": "function",
    "function": {
        "name": "write_workbook",
        "description": "从已导入工作簿创建新的.xlsx副本。一次提交全部 edits，每项含 sheet、region (A1或A1:B5)、kind 和 value 字符串。公式以=开头并在区域内按相对引用填充，clear 用空串。返回新工作簿ID用于继续编辑。",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "workbook_id": {"type": "string"},
                "file_path": {"type": "string"},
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
                                "enum": ["text", "number", "boolean", "formula", "clear"],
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
    raise ValueError("无效的单元格类型或值")


def apply_edits(book, edits):
    if not edits:
        raise ValueError("缺少编辑区域")
    changed = set()
    for edit in edits:
        ws = book[edit["sheet"]]
        a, b, c, d = range_boundaries(edit["region"])
        if not (
            a
            and b
            and c
            and d
            and 1 <= a <= c <= 16384
            and 1 <= b <= d <= 1048576
            and len(changed) + (c - a + 1) * (d - b + 1) <= 50000
        ):
            raise ValueError("区域越界或超过 50000 格")
        kind = edit["kind"]
        value = convert(kind, edit["value"])
        formula = Translator(value, origin=ws.cell(b, a).coordinate) if kind == "formula" else None
        for row in ws.iter_rows(min_row=b, max_row=d, min_col=a, max_col=c):
            for cell in row:
                key = (ws.title, cell.coordinate)
                if isinstance(cell, MergedCell) or key in changed:
                    raise ValueError(f"合并区域非锚点或重复写入 {key}")
                changed.add(key)
                cell.value = formula.translate_formula(cell.coordinate) if formula else value
                if kind == "text":
                    cell.data_type = "s"
    if book.calculation:
        book.calculation.fullCalcOnLoad = True
    return len(changed)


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


def write(reader, delivery, workbook_id, file_path, edits):
    path = Path(os.path.abspath(file_path))
    temp = None
    try:
        if path.suffix.lower() != ".xlsx" or path.resolve() in reader.sources or path.is_symlink():
            raise ValueError("请指定独立的 .xlsx 输出路径")
        if delivery.contracts:
            raise ValueError("当前任务限定 CSV 输出")
        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)
            book = load_workbook(BytesIO(reader.snapshots[workbook_id]))
            try:
                count = apply_edits(book, edits)
                with NamedTemporaryFile(dir=path.parent, suffix=".xlsx", delete=False) as stream:
                    temp = Path(stream.name)
                book.save(temp)
                data = temp.read_bytes()
                verify(book, data)
            finally:
                book.close()
        os.replace(temp, path)
        delivery.pending.discard(path)
        key = reader.register(data)
        return f"已写入 {count} 格到 {path}，新工作簿 {key}"
    except Exception as exc:
        return delivery.reject(
            path, InvalidExport("WORKBOOK_WRITE", "检查区域、值与输出路径。", reason=str(exc))
        )
    finally:
        if temp:
            temp.unlink(missing_ok=True)

"""Read bounded regions of an imported workbook without reopening user paths."""

import json
from io import BytesIO

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula


def _serialize(value):
    if isinstance(value, ArrayFormula):
        return {"formula": value.text, "ref": value.ref}
    if isinstance(value, DataTableFormula):
        return {"data_table": dict(value)}
    return str(value)


class WorkbookReader:
    def __init__(self, *, cache=True):
        self.snapshots = {}
        self.sources = set()
        self.cache = cache
        self._data = self._book = None
        self.loads = self.hits = 0

    def clear_cache(self):
        if self._book is not None:
            self._book.close()
        self._data = self._book = None

    def reset(self):
        self.clear_cache()
        self.snapshots.clear()
        self.loads = self.hits = 0

    def _open(self, data):
        # Only one parsed snapshot per reader, never shared with the writer.
        if self.cache and self._book is not None and self._data is data:
            self.hits += 1
            return self._book
        self.clear_cache()
        book = load_workbook(BytesIO(data), data_only=False)
        self.loads += 1
        if self.cache:
            self._book, self._data = book, data
        return book

    def register(self, data):
        key = f"wb{len(self.snapshots) + 1}"
        self.snapshots[key] = data
        return key

    def read(self, workbook_id, sheet, region):
        if workbook_id not in self.snapshots:
            return "错误: 未知工作簿，请先导入。"
        left, top, right, bottom = range_boundaries(region)
        if not (
            left
            and top
            and right
            and bottom
            and 1 <= left <= right <= 16384
            and 1 <= top <= bottom <= 1048576
        ):
            return "错误: 请使用不超过 200 个单元格的 A1 区域。"
        width = right - left + 1
        if width * (bottom - top + 1) > 200:
            end_col = get_column_letter(min(left + 199, right))
            end_row = top + max(1, 200 // width) - 1
            first = f"{get_column_letter(left)}{top}:{end_col}{end_row}"
            return f"错误: {region} 超过 200 格。可先读 {first}，再按需分块读取其余区域。"
        book = self._open(self.snapshots[workbook_id])
        try:
            ws = book[sheet]
            rows = [
                [getattr(ws._cells.get((r, c)), "value", None) for c in range(left, right + 1)]
                for r in range(top, bottom + 1)
            ]
            merges = [
                str(m)
                for m in ws.merged_cells.ranges
                if m.min_row <= bottom
                and m.max_row >= top
                and m.min_col <= right
                and m.max_col >= left
            ]
            return json.dumps(
                dict(sheet=sheet, region=region, values=rows, merged=sorted(merges)),
                default=_serialize,
                ensure_ascii=False,
            )
        finally:
            if not self.cache:
                book.close()

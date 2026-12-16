"""Read bounded regions of an imported workbook without reopening user paths."""

import json
from io import BytesIO

from openpyxl import load_workbook
from openpyxl.utils import range_boundaries


class WorkbookReader:
    def __init__(self):
        self.snapshots = {}
        self.sources = set()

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
            and (right - left + 1) * (bottom - top + 1) <= 200
        ):
            return "错误: 请使用不超过 200 个单元格的 A1 区域。"
        book = load_workbook(BytesIO(self.snapshots[workbook_id]), data_only=False)
        try:
            ws = book[sheet]
            rows = [
                [cell.value for cell in row]
                for row in ws.iter_rows(min_row=top, max_row=bottom, min_col=left, max_col=right)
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
                default=str,
                ensure_ascii=False,
            )
        finally:
            book.close()

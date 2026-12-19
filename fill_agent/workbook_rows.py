"""Repack records within a rectangle without shifting worksheet coordinates."""

from copy import copy

from openpyxl.utils import column_index_from_string
from openpyxl.worksheet.cell_range import CellRange

ROW_KINDS = ("compact_rows", "dedupe_rows", "keep_rows")


def blank(cell):
    return cell.value is None or (isinstance(cell.value, str) and not cell.value.strip())


def repack(ws, region, kind, value):
    area = CellRange(region)
    if any(not area.isdisjoint(m) for m in ws.merged_cells.ranges):
        raise ValueError("行操作不能跨越合并区域，请缩小范围")
    if any(not area.isdisjoint(CellRange(ref)) for ref in ws.array_formulae.values()):
        raise ValueError("行操作不能移动数组公式")
    rows = list(
        ws.iter_rows(
            min_col=area.min_col, max_col=area.max_col, min_row=area.min_row, max_row=area.max_row
        )
    )
    for row in rows:
        for cell in row:
            if cell.data_type == "f" or cell.hyperlink or cell.comment:
                raise ValueError(f"{cell.coordinate} 有公式、链接或批注，不能直接搬移")
    if kind == "keep_rows":
        # Absolute worksheet row numbers in the requested output order.
        order = [int(s) - area.min_row for s in value.split(",")]
        if len(set(order)) != len(order) or any(i < 0 or i >= len(rows) for i in order):
            raise ValueError("keep_rows 需要范围内不重复的原始行号")
    else:
        key = column_index_from_string(value) - area.min_col if value else None
        if key is not None and not 0 <= key < area.size["columns"]:
            raise ValueError("键列必须在区域内")
        if kind == "dedupe_rows" and key is None:
            raise ValueError("请指定去重键列字母")
        seen = set()
        order = []
        for i, row in enumerate(rows):
            if kind == "compact_rows":
                empty = blank(row[key]) if key is not None else all(map(blank, row))
                if empty:
                    continue
            else:
                signature = (row[key].data_type, row[key].value)
                if signature in seen:
                    continue
                seen.add(signature)
            order.append(i)

    snapshot = [[(c.value, c.data_type, copy(c._style)) for c in rows[i]] for i in order]
    for index, row in enumerate(rows):
        if index >= len(snapshot):
            for cell in row:
                cell.value = None
        else:
            for cell, (original, dtype, style) in zip(row, snapshot[index]):
                cell.value = original
                cell.data_type = dtype
                cell._style = style

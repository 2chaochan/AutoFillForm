"""Bounded write plans and static checks for newly generated Excel formulas."""

from openpyxl.formula.tokenizer import Tokenizer
from openpyxl.formula.translate import Translator, TranslatorError
from openpyxl.utils import get_column_letter, range_boundaries

from .verification import InvalidExport


def bounds(region):
    if not isinstance(region, str):
        raise ValueError("region 必须是 A1 区域")
    a, b, c, d = range_boundaries(region)
    if not (a and b and c and d and 1 <= a <= c <= 16384 and 1 <= b <= d <= 1048576):
        raise ValueError(f"区域越界 {region}")
    return a, b, c, d


def coordinates(items):
    if not isinstance(items, list) or not items:
        raise ValueError("缺少目标区域")
    owners = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict) or set(item) != {"sheet", "region"}:
            raise ValueError("区域需指定 sheet 和 region")
        sheet = item["sheet"]
        if not isinstance(sheet, str) or not sheet.strip():
            raise ValueError("无效的工作表名")
        a, b, c, d = bounds(item["region"])
        if len(owners) + (c - a + 1) * (d - b + 1) > 50000:
            raise ValueError("写入区域超过 50000 格")
        for col in range(a, c + 1):
            letter = get_column_letter(col)
            for row in range(b, d + 1):
                key = (sheet, f"{letter}{row}")
                if key in owners:
                    raise ValueError(
                        f"第 {owners[key] + 1}、{index + 1} 项重复写入 {sheet}!{key[1]}。"
                        "请拆分重叠区域，清空范围应排除要写入的格"
                    )
                owners[key] = index
    return set(owners)


def _review_hint(edits, targets):
    """Flag likely gaps without guessing which cells to overwrite."""
    if all(e["kind"] == "clear" for e in edits):
        return "本次仅清空数据，请检查是否还有筛选条件或其他列的更新要求。"
    formulas = [e for e in edits if e["kind"] == "formula"]
    if not formulas:
        return ""
    if len(edits) == len(targets) == 1:
        a, b, c, d = bounds(targets[0]["region"])
        if (a == c or b == d) and bounds(formulas[0]["region"]) == (a, b, a, b):
            return f"仅写首格。若需整段填充，请将公式区域设为 {targets[0]['region']}。"
    seen = {}
    for edit in formulas:
        a, b, c, d = bounds(edit["region"])
        if a != c or b != d:
            continue
        key = (edit["sheet"], edit["value"])
        addr = f"{get_column_letter(a)}{b}"
        first = seen.setdefault(key, addr)
        if first != addr:
            try:
                translated = Translator(edit["value"], origin=first).translate_formula(addr)
            except (TranslatorError, ValueError, IndexError):
                continue
            if translated != edit["value"]:
                return f"{first} 和 {addr} 公式完全相同，请检查相对引用是否应平移。连续填充可合并为一个区域。"
    return "若需连续填充，请核对首末行列，公式只在 edits.region 内平移。"


def check_plan(edits, required=None, targets=None):
    """The caller requires exact coverage. The model may specify a wider working area."""
    if not edits:
        raise ValueError("edits 不能为空，请提交实际需要变更的单元格")
    actual = coordinates([{"sheet": e["sheet"], "region": e["region"]} for e in edits])
    if required is not None:
        expected = coordinates(required)
        if expected != actual:
            raise InvalidExport(
                "WORKBOOK_TARGET",
                "调用方要求精确覆盖。核对缺漏与越界，按业务要求一次提交全部 edits，不要修改约束。",
                source="contract",
                missing_count=len(expected - actual),
                unexpected_count=len(actual - expected),
                missing=sorted(expected - actual)[:5],
                unexpected=sorted(actual - expected)[:5],
            )
    if targets is None:
        return ""
    planned = coordinates(targets)
    outside = actual - planned
    if outside:
        raise InvalidExport(
            "WORKBOOK_TARGET",
            "edits 超出自报 targets，请核对表名和坐标，移除误写或按需求修正计划。不要补写无关格。",
            source="plan",
            unexpected_count=len(outside),
            unexpected=sorted(outside)[:5],
        )
    if actual == planned or required is not None:
        return ""
    sample = "、".join(f"{e['sheet']}!{e['region']}" for e in edits[:3])
    hint = _review_hint(edits, targets)
    return (
        f"。自报范围内提交 {len(actual)}/{len(planned)} 格（{sample}）。{hint}"
        "请核对是否漏填。确需修正时使用新工作簿 ID，勿重写无关格。"
    )


def checked_formula(value, cell):
    tokens = Tokenizer(value)
    stack = []
    for token in tokens.items:
        if token.subtype == "OPEN":
            name = token.value[:-1].upper()
            if name in {"AGGREGATE", "TEXTJOIN"}:
                token.value = "_xlfn." + token.value
            stack.append(name.removeprefix("_XLFN."))
        elif token.subtype == "CLOSE":
            if not stack:
                raise ValueError("公式括号不匹配")
            stack.pop()
        elif token.subtype == "ERROR" and token.value.upper() == "#REF!":
            raise ValueError(f"{cell.coordinate} 公式含失效引用 #REF!")
        elif token.subtype == "RANGE":
            # These functions consume reference geometry, not the cell's value.
            if stack and stack[-1] in {"ROW", "COLUMN", "ROWS", "COLUMNS"}:
                continue
            prefix, sep, address = token.value.rpartition("!")
            try:
                a, b, c, d = range_boundaries(address)
            except ValueError:
                continue  # Named ranges and structured table references.
            if b is None and any(
                fn in {"TRIM", "SUMPRODUCT", "LOWER", "UPPER", "CLEAN"} for fn in stack
            ):
                raise ValueError(f"{cell.coordinate} 数组运算使用整列 {address}，请限定数据行")
            if (
                sep
                and prefix.strip("'").replace("''", "'").casefold() != cell.parent.title.casefold()
            ):
                continue
            if min(a or 1, c or 16384) <= cell.column <= max(a or 1, c or 16384) and min(
                b or 1, d or 1048576
            ) <= cell.row <= max(b or 1, d or 1048576):
                raise ValueError(
                    f"{cell.coordinate} 公式直接自引用 {token.value}，请使用原始数据或先取值"
                )
    if stack:
        raise ValueError("公式括号不匹配")
    result = tokens.render()
    if len(result) > 8192:
        raise ValueError("公式超过 8192 字符")
    return result

"""Excel 导入：识别表头、展开合并单元格、清洗字段并写入 SQLite。"""

import os
import re
import sqlite3
from contextlib import closing
from typing import Dict, List, Tuple

from openpyxl import load_workbook

from .metadata import MetadataManager


class ExcelImporter:
    """Excel 导入器：将多 Sheet Excel 文件导入 SQLite 数据库"""

    def __init__(self, db_path: str):
        """
        初始化 Excel 导入器

        Args:
            db_path: SQLite 数据库文件路径
        """
        self.db_path = db_path
        self.metadata_manager = MetadataManager(db_path)

    def _connect(self) -> sqlite3.Connection:
        """创建数据库连接:封装数据库连接逻辑，避免重复写连接代码，下划线开头表示 “内部方法”（建议只在类内部调用）"""

        conn = sqlite3.connect(self.db_path)

        conn.row_factory = sqlite3.Row

        return conn

    # 表头识别逻辑（从原代码完整保留）

    def _is_title_row(self, row: List[str]) -> bool:
        """
        判断一行是否是需要过滤的行（大标题行 / 空行）。

        判定规则：
        - 空行 -> True
        - 所有有效单元格内容相同（合并单元格导致）-> True
        - 有效单元格数远小于总列数（跨列合并，<30%）-> True

        Returns:
            True 表示该行是标题行或空行，应跳过
        """
        valid_cells = [cell.strip() for cell in row if cell.strip()]

        if len(valid_cells) == 0:
            return True

        # 规则1：所有有效单元格内容都相同（合并单元格导致）
        all_same = all(cell == valid_cells[0] for cell in valid_cells)

        # 规则2：有效单元格数远小于总列数（跨列合并）
        is_span = len(valid_cells) / len(row) < 0.3 if len(row) > 0 else True

        return all_same or is_span

    def _find_header_row(
        self, all_data: List[List[str]], max_header_row: int = 10
    ) -> Tuple[int, List[str]]:
        """
        纯通用表头识别：完全不依赖关键词，仅通过行特征判断（过滤大标题行），找到最可能是表头的行。
        :param all_data: 清洗后的二维列表（all_data），每行是一个列表
        :param max_header_row: 表头最多出现在前N行（默认前5行，可调整）
        :return: header_idx（表头行索引）、headers（有效表头字段）

        评分维度（与原代码一致）：
        - 文本占比（50%）：表头以文本为主，数据行多含数字
        - 字段完整度（30%）：表头通常是列数最全的行
        - 长度特征（20%）：表头字段名通常比数据短

        Returns:
            (header_idx, headers) — 表头行索引和有效表头字段列表组成的元组
            如果未找到，返回 (-1, [])
        """
        header_idx = -1
        headers = []
        best_score = 0

        # 只遍历前N行（表头几乎不会出现在数据中间）
        for idx, row in enumerate(all_data[:max_header_row]):
            # 过滤大标题行/空行
            if self._is_title_row(row):
                continue

            valid_cells = [cell.strip() for cell in row if cell.strip()]

            # ------------- 核心：计算行的「表头特征得分」-------------
            # 特征1：纯文本占比（表头以文本为主，数据行多含数字）
            text_count = 0
            number_count = 0
            for cell in valid_cells:
                # 排除数字（含小数、负数、百分比、金额），比如这些-100、1,200、99.9%、￥5000经过清洗后都是纯数字，应该算作数字而非文本
                cell_clean = (
                    cell.replace(".", "")
                    .replace("-", "")
                    .replace("%", "")
                    .replace("￥", "")
                    .replace(",", "")
                )
                if cell_clean.isdigit():
                    number_count += 1
                else:
                    text_count += 1
            text_ratio = text_count / len(valid_cells) if len(valid_cells) > 0 else 0

            # 特征2：有效字段数占比
            field_ratio = len(valid_cells) / len(row) if len(row) > 0 else 0

            # 特征3：字段长度特征（表头字段名通常较短）
            avg_length = (
                sum(len(cell) for cell in valid_cells) / len(valid_cells)
                if len(valid_cells) > 0
                else 0
            )
            length_score = max(0, 1 - (avg_length / 10))

            # 总得分
            total_score = (text_ratio * 0.5) + (field_ratio * 0.3) + (length_score * 0.2)

            if total_score > best_score:
                best_score = total_score
                header_idx = idx
                headers = valid_cells

        # 兜底规则：如果评分未找到，取字段数最多的行
        if header_idx == -1 and len(all_data) > 0:
            max_fields = 0
            for idx, row in enumerate(all_data[:max_header_row]):
                if self._is_title_row(row):
                    continue
                valid_cells = [cell.strip() for cell in row if cell.strip()]
                if len(valid_cells) > max_fields:
                    max_fields = len(valid_cells)
                    header_idx = idx
                    headers = valid_cells

        return header_idx, headers

    # 字段名清洗与建表逻辑

    def _clean_field_name(self, field: str, fallback_idx: int) -> str:
        """
        清洗单个字段名，使其符合 SQLite 标识符规范。

        规则：
        - 保留中文、字母、数字、下划线
        - 其他字符替换为下划线
        - 首尾下划线去除
        - 如果结果为空，使用 fallback（col_N）

        Args:
            field:         原始字段名
            fallback_idx:  空字段名的兜底序号
        """
        clean = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9_]", "_", field.strip())
        # field.strip() 是去掉首尾空格，避免字段名前后有空格导致数据库建表失败
        # re.sub(pattern, repl, string) re.sub (正则模式，替换成什么，待处理字符串)，把所有匹配正则的字符，替换为指定字符。

        clean = clean.strip("_")
        return clean if clean else f"col_{fallback_idx}"

    def _validate_columns(self, columns: List[str]) -> None:
        """在改动旧表前拒绝字段冲突，遵循 SQLite 对 ASCII 标识符的大小写规则。"""
        seen = set()
        for column in columns:
            key = column.lower()
            if key in seen:
                raise ValueError(f"字段名冲突：清洗后的字段 '{column}' 重复，请调整 Excel 表头")
            seen.add(key)

    def _create_table(self, conn: sqlite3.Connection, table_name: str, columns: List[str]):
        """在调用方事务内替换表；不独立提交，建表失败由调用方回滚。"""
        col_defs = ", ".join(f"`{col}` TEXT" for col in columns)
        conn.execute(f"DROP TABLE IF EXISTS `{table_name}`")
        conn.execute(f"CREATE TABLE `{table_name}` ({col_defs})")

    def _insert_data(
        self, conn: sqlite3.Connection, table_name: str, columns: List[str], rows: List[List[str]]
    ) -> int:
        """在调用方事务内批量写入，不忽略错误或把失败当作零行成功。"""
        col_list = ", ".join(f"`{col}`" for col in columns)
        placeholders = ", ".join("?" for _ in columns)
        cursor = conn.executemany(
            f"INSERT INTO `{table_name}` ({col_list}) VALUES ({placeholders})", rows
        )
        return cursor.rowcount

    def _replace_sheet_data(
        self,
        table_name: str,
        sheet_name: str,
        columns: List[str],
        rows: List[List[str]],
        source_file: str,
    ) -> int:
        """每个 Sheet 一个事务：表替换、数据和元数据要么同时提交，要么全部回滚。"""
        self._validate_columns(columns)
        if (
            table_name.lower() == self.metadata_manager.metadata_table.lower()
            or table_name.lower().startswith("sqlite_")
        ):
            raise ValueError(f"表名 '{table_name}' 为系统保留名称，请调整 Sheet 名称")
        with closing(self._connect()) as conn:
            with conn:
                # 必须在 DROP/CREATE 之前显式 BEGIN，确保 SQLite DDL 也能回滚。
                conn.execute("BEGIN IMMEDIATE")
                self._create_table(conn, table_name, columns)
                inserted = self._insert_data(conn, table_name, columns, rows)
                if not self.metadata_manager.record_table(
                    table_name=table_name,
                    original_sheet_name=sheet_name,
                    columns=columns,
                    row_count=inserted,
                    source_file=source_file,
                    connection=conn,
                ):
                    raise sqlite3.DatabaseError("元数据写入失败")
        return inserted

    # 数据行过滤逻辑（从原代码完整保留）

    def _filter_valid_rows(self, data_rows: List[List[str]], headers: List[str]) -> List[List[str]]:
        """
        过滤无效数据行，保留有效业务数据。

        过滤规则（与原代码一致）：
        1. 行长度对齐（匹配表头字段数）
        2. 过滤全空行
        3. 过滤前 3 列均为空的行
        4. 过滤重复表头行（相似度 >= 0.7）
        5. 保留至少有一个非空单元格的行

        Args:
            data_rows: 表头行之后的所有数据行
            headers:   表头字段列表

        Returns:
            过滤后的有效数据行列表
        """

        # 可配置通用参数（无业务相关性，所有表格都适用）
        EMPTY_CHECK_COLS = 3
        HEADER_SIMILARITY_THRESHOLD = 0.7

        # 预处理：提取表头的有效单元格（去空、去重），用于相似度对比
        header_valid_cells = [cell.strip() for cell in headers if cell.strip()]
        header_unique = list(set(header_valid_cells))
        header_len = len(header_unique) if header_unique else 0

        valid_rows = []
        target_length = len(headers)

        for row in data_rows:
            # 1. 行长度对齐
            if len(row) < target_length:
                row = row + [""] * (target_length - len(row))
            elif len(row) > target_length:
                row = row[:target_length]

            # 2. 过滤全空行
            if all(cell.strip() == "" for cell in row):
                continue

            # 3. 过滤前 N 列均为空的行
            if all(cell.strip() == "" for cell in row[:EMPTY_CHECK_COLS]):
                continue

            # 4. 过滤重复表头行
            row_valid_cells = [cell.strip() for cell in row if cell.strip()]
            row_unique = list(set(row_valid_cells))
            if header_len > 0 and len(row_unique) > 0:
                common_cells = len(set(row_unique) & set(header_unique))
                similarity = common_cells / header_len
                # 相似度≥阈值 → 判定为重复表头，跳过
                if similarity >= HEADER_SIMILARITY_THRESHOLD:
                    continue

            # 5. 保留至少有一个非空单元格的行
            if any(cell.strip() != "" for cell in row):
                valid_rows.append(row)
        return valid_rows

    # 合并单元格处理（从原代码完整保留）

    def _read_sheet_data(self, ws) -> List[List[str]]:
        """
        读取工作表所有数据，处理合并单元格。

        合并单元格的特点：只有左上角单元格有值，其他被合并的单元格为空。
        此方法遍历每个单元格，如果它在合并范围内，取左上角单元格的值。

        Args:
            ws: openpyxl 工作表对象，ws（工作表）：是具体的某个 Sheet（比如 “学生信息”），只有拿到这个 “文件”，才能读取 / 修改里面的单元格、行、列数据

        Returns:
            二维列表，每个元素是一行的单元格值列表
        """
        merged_ranges = list(ws.merged_cells.ranges)

        max_col = ws.max_column
        all_data = []
        # 用enumerate获取当前行的实际行号（start=1，Excel行号从1开始）
        for row_num, _ in enumerate(ws.iter_rows(values_only=False), start=1):
            # 遍历工作表的每一行（返回的是“单元格对象组成的行”）

            row_data = []
            # 遍历每一列（从1到max_col，强制覆盖所有列，不管单元格是否存在）

            for col_idx in range(1, max_col + 1):
                cell = ws.cell(row=row_num, column=col_idx)
                # 处理值（None 转 ""）
                cell_val = str(cell.value).strip() if cell.value is not None else ""

                # 检查是否在合并范围内（不管单元格是不是合并范围的，都会走这个流程）
                for merged_range in merged_ranges:
                    if cell.coordinate in merged_range:
                        top_left_cell = ws[merged_range.coord.split(":")[0]]

                        cell_val = (
                            str(top_left_cell.value).strip()
                            if top_left_cell.value is not None
                            else ""
                        )
                        break
                row_data.append(cell_val)
            all_data.append(row_data)
            # all_data 是一个列表的列表（二维列表）

        return all_data

    # 主入口

    def _project(self, data, unique, adaptive):
        """Keep source positions. Fall back to a coordinate grid for uncertain headers."""
        idx, headers = self._find_header_row(data, max_header_row=10)
        if adaptive:
            first = next((i for i, row in enumerate(data) if any(row)), None)
            if first is None:
                return None
            values = [v for v in data[first] if v]
            # Never consume a later data record as the header of a sparse sheet.
            if (
                first == idx
                and any(any(row) for row in data[first + 1 :])
                and all(
                    not v.startswith("=") and not v.replace(".", "", 1).isnumeric() for v in values
                )
            ):
                headers = data[first]
            else:
                idx, headers = -1, [""] * len(data[first])
            rows = [row for row in data[idx + 1 :] if any(row)]
        else:
            if idx < 0 or not headers:
                return None
            rows = self._filter_valid_rows(data[idx + 1 :], headers)
        columns = [self._clean_field_name(h, i + 1) for i, h in enumerate(headers)]
        if unique:
            reserved = {c.lower() for c in columns}
            used = set()
            for i, base in enumerate(columns):
                name = base
                suffix = 2
                while name.lower() in used:
                    name = f"{base}_{suffix}"
                    suffix += 1
                    if name.lower() in reserved:
                        name = base
                used.add(name.lower())
                columns[i] = name
        return idx, headers, columns, rows

    def import_excel(self, excel_path: str, *, unique=False, adaptive=False, snapshot=None) -> Dict:
        """
        导入 Excel 文件到数据库。

        流程：
        1. 加载 Excel 工作簿
        2. 遍历每个 Sheet：
           a. 读取数据（处理合并单元格）
           b. 识别表头行
           c. 过滤无效数据行
           d. 清洗字段名
           e. 创建业务表
           f. 插入数据
           g. 记录元数据（只有在import_excel中会在建立好的元数据表中插入数据）
        3. 返回结构化结果

        Args:
            excel_path: Excel 文件路径

        Returns: # 可以看成是一个小总结
            {
            "success": bool,                     # bool：布尔值 True/False，代表整体处理是否成功
            "tables": [                          # tables：列表，列表里面每一项是一个table字典对象
                {
                    "table_name": str,           # str字符串：生成的数据库表名
                    "original_sheet_name": str,  # str字符串：Excel原始sheet名称
                    "columns": [str, ...],       # [str,...]：字符串列表，代表该表的列名集合
                    "row_count": int             # int整数：该表有效数据行数
                },
                ...                              # ...代表列表里还可以有更多个这种table对象
            ],
            "skipped_sheets": [str, ...],        # [str,...]：字符串列表，被跳过、没有处理的sheet名字集合
            "error": str | None                  # str|None：出错信息，成功的时候为None，失败存错误文本
            }
        """
        result = {
            "success": False,
            "tables": [],
            "skipped_sheets": [],
            "error": None,
        }

        # excel_path：传入的 Excel 文件路径（字符串类型，如"D:/竞赛数据.xlsx"）
        if not os.path.exists(excel_path):
            result["error"] = f"Excel文件不存在: {excel_path}"
            return result

        # 加载 Excel
        try:
            wb = load_workbook(snapshot if snapshot is not None else excel_path, data_only=False)
        except Exception as e:
            result["error"] = f"加载Excel失败: {e}"
            return result

        result["sheets"] = list(wb.sheetnames)
        seen_table_names = set()
        try:
            # 遍历每个 Sheet
            for sheet_name in wb.sheetnames:
                # wb.sheetnames 是这个对象的一个只读属性，作用是：返回一个列表，列表中的每个元素是 Excel 文件里所有 Sheet 的名称字符串。顺序和你在 Excel 里看到的 Sheet 标签顺序完全一致。
                ws = wb[sheet_name]

                print(f"\n----------------处理Sheet：{sheet_name}----------------")

                # 1. 读取数据（处理合并单元格）
                # all_data 是一个二维列表，里面每个元素都是一行的单元格值列表（每个单元格值都是字符串类型，空单元格是 ""）
                all_data = self._read_sheet_data(ws)

                if len(all_data) == 0:
                    result["skipped_sheets"].append(f"{sheet_name}（空Sheet）")
                    continue

                projection = self._project(all_data, unique, adaptive)
                if projection is None:
                    result["skipped_sheets"].append(f"{sheet_name}（未找到表头或空白）")
                    continue
                header_idx, headers, columns, valid_rows = projection
                if not valid_rows:
                    result["skipped_sheets"].append(f"{sheet_name}（无有效数据）")
                    continue

                # 5. 生成表名（清洗 Sheet 名，不加 table_type 前缀）
                table_name = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9_]", "_", sheet_name).strip("_")
                if not table_name:
                    table_name = f"sheet_{len(result['tables']) + 1}"

                # 清洗后的同名 Sheet 不得在本次导入中互相覆盖。
                if table_name.lower() in seen_table_names:
                    result["skipped_sheets"].append(f"{sheet_name}（清洗后表名冲突: {table_name}）")
                    continue
                seen_table_names.add(table_name.lower())

                try:
                    inserted = self._replace_sheet_data(
                        table_name, sheet_name, columns, valid_rows, excel_path
                    )
                except (sqlite3.Error, ValueError) as exc:
                    result["skipped_sheets"].append(f"{sheet_name}（导入失败: {exc}）")
                    continue

                result["tables"].append(
                    {
                        "table_name": table_name,
                        "original_sheet_name": sheet_name,
                        "columns": columns,
                        "row_count": inserted,
                        "header_row": header_idx + 1 or None,
                        "source_headers": headers,
                    }
                )

        finally:
            wb.close()

        result["success"] = len(result["tables"]) > 0
        if not result["success"]:
            result["error"] = "所有Sheet均导入失败或无有效数据"
            if result["skipped_sheets"]:
                result["error"] += ": " + "; ".join(result["skipped_sheets"])

        return result

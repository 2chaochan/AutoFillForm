"""SQLite 元数据管理：记录导入表、字段、行数与来源。"""

import json
import sqlite3
from datetime import datetime
from typing import Dict, List


class MetadataManager:
    """元数据管理器：负责业务表元数据的增删查"""

    def __init__(self, db_path: str):
        """
        初始化元数据管理器，自动创建元数据表。

        Args:
            db_path: SQLite 数据库文件路径
        """

        self.db_path = db_path
        self.metadata_table = "metadata_table"
        # 强化校验：调用_init_metadata_table方法创建元数据表
        # 如果创建失败（返回False），直接抛出异常，终止实例化（避免后续操作无意义）
        if not self._init_metadata_table():
            # self._init_metadata_table () 的返回值不是 0/1，是布尔值 True/False
            raise RuntimeError("元数据表创建失败，初始化终止")

    def _connect(self) -> sqlite3.Connection:
        """创建数据库连接:封装数据库连接逻辑，避免重复写连接代码，下划线开头表示 “内部方法”（建议只在类内部调用）"""

        conn = sqlite3.connect(self.db_path)

        conn.row_factory = sqlite3.Row

        return conn

    def _init_metadata_table(self):
        """创建元数据表（如果不存在）"""
        conn = None
        try:
            conn = self._connect()
            cursor = conn.cursor()

            cursor.execute(f"""
                CREATE TABLE IF NOT EXISTS `{self.metadata_table}` (
                    `table_id` INTEGER PRIMARY KEY AUTOINCREMENT,
                    `table_name` TEXT NOT NULL UNIQUE,
                    `original_sheet_name` TEXT NOT NULL,
                    `columns` TEXT NOT NULL,
                    `row_count` INTEGER DEFAULT 0,
                    `source_file` TEXT NOT NULL,
                    `created_at` DATETIME NOT NULL
                )
            """)
            # 定义了 7 个字段，涵盖 “table_id主键 ID、table_name业务表名、original_sheet_name原始工作表名、columns字段名列表、row_count数据行数、source_file源文件、created_at创建时间”，且通过NOT NULL/UNIQUE保证数据完整性

            conn.commit()
            return True
        except sqlite3.Error as e:
            print(f"❌ 创建元数据表失败：{str(e)}")
            return False
        finally:
            if conn:
                conn.close()

    def record_table(
        self,
        table_name: str,
        original_sheet_name: str,
        columns: List[str],
        row_count: int,
        source_file: str,
    ) -> bool:
        """
        记录或更新一张表的元数据。
        使用 INSERT OR REPLACE：如果表名已存在（UNIQUE 约束），
        则更新元数据（适用于重新导入同一个 Excel 的场景）。
        Args:
            table_name:          数据库中的表名
            original_sheet_name: Excel 原始 Sheet 名
            columns:             字段名列表
            row_count:           数据行数
            source_file:         源 Excel 文件路径
        Returns:
            True 表示成功，False 表示失败

        注注注：table_id是自增主键，SQLite 自动维护，不需要我们手动插入。新增记录时 SQLite 自动分配数字，不用你传值**。
        """
        conn = None
        try:
            conn = self._connect()
            cursor = conn.cursor()
            # 这是一条 SQLite 的**插入或替换语句**，用来往元数据表写入一行元数据。
            insert_sql = f"INSERT OR REPLACE INTO `{self.metadata_table}` (`table_name`, `original_sheet_name`, `columns`, `row_count`, `source_file`, `created_at`) VALUES (?, ?, ?, ?, ?, ?)"

            cursor.execute(
                insert_sql,
                (
                    table_name,
                    original_sheet_name,
                    json.dumps(columns, ensure_ascii=False),
                    row_count,
                    source_file,
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )

            conn.commit()
            print(f"✅ 元数据记录成功，table_name={table_name}")
            return True
        except sqlite3.Error as e:
            print(f"❌ [元数据写入失败] {e}")
            return False
        finally:
            if conn:
                conn.close()

    def list_all_tables(self) -> List[Dict]:
        """
        查询所有表的元数据。

        LLM 通过此方法获取所有表信息，然后自行语义判断哪些表与用户需求相关。
        不再需要 table_type 做预过滤。

        Returns:
            字典列表，每个字典包含：
            - table_name:          表名
            - original_sheet_name: 原始 Sheet 名
            - columns:             字段名列表（已从 JSON 解析）
            - row_count:           数据行数
            - source_file:         源文件路径
            - created_at:          创建时间
        """
        conn = None
        try:
            conn = self._connect()
            cursor = conn.cursor()
            select_sql = f"SELECT `table_name`, `original_sheet_name`, `columns`, `row_count`, `source_file`, `created_at` FROM `{self.metadata_table}` ORDER BY `table_id`"
            cursor.execute(select_sql)
            rows = cursor.fetchall()
            # rows不是sqlite3.Row对象，它的里面每一项是sqlite3.Row对象。
            result = []
            for row in rows:
                row_dict = dict(row)
                try:
                    row_dict["columns"] = json.loads(row_dict["columns"])
                    # 从数据库读出来的columns是JSON 格式字符串（存入的时候用的json.dumps()）；json.loads()把这个字符串解析还原成 Python 的列表对象，再重新赋值给字典里的columns。
                except json.JSONDecodeError:
                    row_dict["columns"] = []
                result.append(row_dict)
            print(f"✅ 查询元数据表成功，共拿到 {len(result)} 条表元数据")
            return result
        except sqlite3.Error as e:
            print(f"❌ [元数据查询失败] {e}")
            return []
        finally:
            if conn:
                conn.close()

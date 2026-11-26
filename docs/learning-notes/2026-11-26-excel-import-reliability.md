# 2026-11-26 Excel 导入可靠性学习笔记

今天学习的模块是 Excel 导入可靠性，主要涉及 `ExcelImporter` 与 `MetadataManager`。对应修复提交：[c60d72a](https://github.com/2chaochan/AutoFillForm/commit/c60d72ace3f03040142709adc1286a8a8c7475ee)。

这次修复建立了一条明确约束：**一个 Sheet 的表替换、数据写入和元数据更新共同成功；任何一步失败，保留这个 Sheet 导入前的数据库状态。**

## 1. 原来的流程为什么会丢数据

假设数据库已经有一张 `Awards` 表，新 Excel 也准备导入这张表。旧实现先删除旧表，再创建新表，之后用其他连接分别插入数据、记录元数据。每一步独立管理提交，后面的失败无法撤销前面已经完成的修改。

一个可复现的例子是字段清洗冲突：

| Excel 原字段 | 清洗后的数据库字段 |
| --- | --- |
| `Student-ID` | `Student_ID` |
| `Student ID` | `Student_ID` |

清洗函数会把空格、短横线等字符替换为下划线，因此两个不同表头会变成同一个字段。旧流程删除旧表之后，新表因重名列创建失败，结果是旧表消失，元数据却可能仍然记录它存在。

这里暴露出两个问题：可以提前发现的输入错误没有提前拦截；一个业务动作被拆成了多个独立提交。

## 2. 先校验，减少进入写入阶段的错误

在 [excel_importer.py](../../fill_agent/excel_importer.py) 中，先通过 `_clean_field_name()` 清洗字段，再由 `_validate_columns()` 检查清洗后的名称。

```text
读取 Excel → 识别表头 → 过滤数据 → 清洗名称 → 检查冲突 → 开启写入事务
```

检查原始表头还不够，因为真正用于建表的是清洗后的名称。实现用集合记录已经出现的名称，并将 ASCII 字母转为小写比较，从而同时拦截 `Student_ID` 重复和 `ID`、`id` 这样的大小写冲突。

发现冲突后拒绝当前 Sheet，并返回具体原因。自动给字段加后缀可能改变业务含义，所以当前实现要求用户调整表头。

同样的保护还包括：

- 同一工作簿内，`Awards-One` 和 `Awards One` 都会生成 `Awards_One`，后出现的同名候选 Sheet 会被跳过，避免覆盖前一个。
- `metadata_table` 和 `sqlite_` 开头的表名被拒绝，避免业务 Sheet 覆盖元数据表或使用 SQLite 保留名称。

## 3. 事务把多个 SQL 操作变成一个业务单元

本项目把以下操作放在同一个连接、同一个显式事务中：

```mermaid
flowchart TD
    A[字段与表名校验通过] --> B[BEGIN IMMEDIATE]
    B --> C[删除旧表并创建新表]
    C --> D[批量插入新数据]
    D --> E[写入表元数据]
    E --> F[提交事务]
    C -. 异常 .-> R[回滚事务]
    D -. 异常 .-> R
    E -. 异常 .-> R
    R --> K[恢复导入前的表结构 数据和元数据]
```

`_replace_sheet_data()` 是事务的拥有者。它调用的 `_create_table()`、`_insert_data()` 和 `record_table(connection=conn)` 共享连接，内部不单独提交。

| 操作 | 职责 |
| --- | --- |
| `BEGIN IMMEDIATE` | 在替换旧表之前显式开始写事务 |
| `DROP / CREATE` | 在该事务内重建业务表 |
| `executemany()` | 使用参数绑定批量写入数据 |
| `record_table(connection=conn)` | 在相同事务内记录字段、行数和来源 |
| `with conn` 正常退出 | 提交已开启的事务 |
| 异常离开 `with conn` | 回滚已开启的事务 |

`BEGIN IMMEDIATE` 会立即尝试开启写事务；其他连接已有写事务时，它可能因忙碌而失败。因此它帮助提前发现写入竞争，但不会让 SQLite 支持任意多个并发写入者。[SQLite 事务说明](https://www.sqlite.org/lang_transaction.html#deferred_immediate_and_exclusive_transactions)

## 4. 为什么显式 BEGIN，还要区分两个 with

核心结构如下，省略了函数参数和具体写入语句：

```python
with closing(self._connect()) as conn:
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        self._create_table(conn, table_name, columns)
        inserted = self._insert_data(conn, table_name, columns, rows)
        # 元数据必须使用这个 conn，不能另开连接独立提交。
```

外层 `closing(...)` 负责最终关闭数据库连接，内层 `with conn` 负责结束已开启的事务。Python 的连接上下文管理器本身既不自动开启新事务，也不关闭连接，因此项目在执行 `DROP/CREATE` 前显式开启事务，并单独安排资源释放。[Python 3.11 连接上下文管理器说明](https://docs.python.org/3.11/library/sqlite3.html#how-to-use-the-connection-context-manager)

这样即使异常发生，回滚和关闭连接也各有明确负责人。工作簿另有 `finally: wb.close()`，避免读取或导入失败后继续占用文件。

## 5. 元数据为什么必须一起提交

业务表存放实际记录；元数据存放表名、字段、行数和 Excel 来源，供 Agent 的 `list_tables` 工具了解数据库。两者不一致时，Agent 可能根据不存在的表或错误字段继续生成 SQL。

因此，“数据插入成功但元数据写入失败”仍被视为当前 Sheet 导入失败，需要回滚整个事务。

[metadata.py](../../fill_agent/metadata.py) 中的 `record_table()` 有两种连接管理方式：

| 调用方式 | 谁提交或回滚 | 谁关闭连接 | 错误如何传递 |
| --- | --- | --- | --- |
| 不传 `connection` | `record_table()` | `record_table()` | 返回布尔结果 |
| 传入 `connection=conn` | 外层导入器 | 外层导入器 | 数据库异常向外抛出 |

使用调用方连接时，内部不提前提交，也不关闭它。如果返回失败，导入器同样会主动抛出异常，让事务回滚。这个设计也保留了原来独立调用元数据管理器的方式。

## 6. 为什么异常要先触发回滚，再转换成工具结果

以前插入异常可能被转换成 `0`，后续代码仍然把它当作“成功导入零行”处理。这样会掩盖失败原因。

现在的路径是：

```text
写入步骤抛出异常
    → 异常离开 with conn，回滚事务
    → closing 关闭连接
    → 外层捕获 sqlite3.Error / ValueError
    → 把失败原因放入 skipped_sheets
    → 继续处理其他 Sheet
```

异常必须离开事务块，才能让连接上下文管理器按失败路径结束事务。若在事务块内吞掉异常并正常退出，前面已经完成的写入就可能被提交。

## 7. 事务边界为什么选择单个 Sheet

当前项目允许多 Sheet 部分成功。假设工作簿有 A、B、C 三个 Sheet：

| Sheet | 结果 | 数据库行为 |
| --- | --- | --- |
| A | 成功 | 提交 A 的新数据和元数据 |
| B | 写入失败 | 回滚 B，保留其旧状态 |
| C | 成功 | 提交 C 的新数据和元数据 |

只要有 Sheet 成功，整体结果的 `success` 就为真；失败或跳过的 Sheet 记录在 `skipped_sheets` 中。全部失败时，`error` 包含原因。调用方应同时查看成功列表和跳过列表。

这个边界适合逐张工作表处理的当前交互方式。如果业务要求整份工作簿全部成功才更新数据库，就需要重新设计为工作簿级事务；目前没有实现这种语义。

## 8. 如何证明失败后真的恢复了

测试位于 [test_import_reliability.py](../../tests/test_import_reliability.py)，共有 23 项用例。重点是检查失败之后的真实数据库状态，而不仅是检查错误字符串。

其中的故障注入测试会先执行真实写入，再故意抛出异常，覆盖建表、插入和元数据阶段；还使用 SQLite 触发器真实拒绝元数据写入。测试将失败前后的表结构、记录和完整元数据进行比较。

| 测试场景 | 要验证的保证 |
| --- | --- |
| 清洗后字段重名 | 旧表和元数据不变 |
| 替换表、插入或元数据阶段失败 | 已执行的修改全部回滚 |
| 新表首次导入失败 | 不留下空业务表或错误元数据 |
| 正常重复导入 | 更新数据与元数据，不追加重复行 |
| 多 Sheet 部分成功 | 成功项提交，失败项保留旧状态 |
| 名称冲突或保留名称 | 不发生意外覆盖 |
| 读取或写入异常 | 工作簿与数据库连接按职责释放 |
| GBK 输出环境 | 移除固定 emoji 后，导入和元数据日志可正常输出 |

在项目根目录运行：

```powershell
.\.venv\Scripts\python -m pytest tests/test_import_reliability.py
```

## 9. 一个可以独立运行的回滚实验

下面的示例只在临时目录创建数据库，不访问项目原有数据。复制为临时 Python 脚本运行，可以观察“删除并重建表后失败，旧记录仍恢复”。

```python
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

with TemporaryDirectory() as directory:
    with closing(sqlite3.connect(Path(directory) / "demo.db")) as conn:
        conn.execute("CREATE TABLE awards (name TEXT)")
        conn.execute("INSERT INTO awards VALUES (?)", ("old record",))
        conn.commit()

        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DROP TABLE awards")
                conn.execute("CREATE TABLE awards (name TEXT)")
                # 故意写入不存在的字段，触发回滚。
                conn.execute("INSERT INTO awards (missing_column) VALUES ('new')")
        except sqlite3.OperationalError:
            pass

        rows = conn.execute("SELECT name FROM awards").fetchall()
        assert rows == [("old record",)]
        print(rows)
```

预期输出为 `[('old record',)]`。把异常捕获放在 `with conn` 外，才能让连接上下文看到异常并回滚。

## 10. 本次保证和后续学习方向

本次保证的是单个 Sheet 在数据库写入失败时的原子性与状态一致性。已经成功提交的历史修改、数据库外的文件操作，不在这个事务的回滚范围内。

表头识别、空单元格对齐、公式读取、大文件内存占用仍有独立的改进空间；事务也不代替备份、权限或任务恢复机制。

复习时可以对照代码回答四个问题：哪些步骤属于同一个业务动作？事务由谁拥有？异常是否能到达回滚边界？失败后的实际状态用什么测试证明？

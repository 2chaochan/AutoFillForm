"""Per-run CSV contracts, bounded repair feedback and atomic publication."""

import csv
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


class InvalidExport(ValueError):
    def __init__(self, code, suggestion, **details):
        super().__init__(code)
        self.details = {"error_code": code, "suggestion": suggestion, **details}


def check_header(columns):
    names = [name.strip().casefold() for name in columns]
    if not names or not all(names):
        raise InvalidExport("EMPTY_COLUMN", "为每一列指定非空别名。")
    if len(set(names)) != len(names):
        raise InvalidExport(
            "DUPLICATE_COLUMN",
            "使用唯一别名。合并导出自动添加竞赛名称，请从 output_fields 移除该列。",
            actual_columns=columns,
        )


def validate_csv(path, header, count, contract):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        actual = next(reader, [])
        check_header(actual)
        expected = contract.get("columns", header)
        if actual != expected or actual != header:
            raise InvalidExport(
                "HEADER_MISMATCH",
                "修正 SELECT 别名和字段顺序。",
                expected_columns=expected,
                actual_columns=actual,
            )
        total = 0
        for total, row in enumerate(reader, 1):
            if len(row) != len(actual):
                raise InvalidExport("ROW_WIDTH", "检查字段数量。", data_row=total)
        expected_count = contract.get("row_count", count)
        if total != expected_count or total != count:
            raise InvalidExport(
                "ROW_COUNT",
                "检查筛选和关联条件，勿伪造或截断数据。",
                expected_rows=expected_count,
                actual_rows=total,
            )


class Delivery:
    """A contract is supplied by the caller, never inferred from the candidate itself."""

    def __init__(self, outputs=None, repairs=2):
        if not isinstance(outputs, (dict, type(None))) or type(repairs) is not int or repairs < 0:
            raise ValueError("无效的导出约束或修复次数")
        self.contracts = {}
        for name, spec in (outputs or {}).items():
            if not isinstance(name, str) or not name.strip() or not isinstance(spec, dict):
                raise ValueError("输出应为文件路径到约束对象的映射")
            path = Path(os.path.abspath(name))
            allowed = (
                {"checks", "targets"}
                if path.suffix.lower() == ".xlsx"
                else {"columns", "row_count"}
            )
            if path in self.contracts or set(spec) - allowed:
                raise ValueError("重复的输出路径或未知约束")
            if "targets" in spec:
                from .workbook_guards import coordinates

                coordinates(spec["targets"])
            if "checks" in spec:
                from .workbook_writer import validate_checks

                validate_checks(spec["checks"])
            if "columns" in spec:
                cols = spec["columns"]
                if not isinstance(cols, list) or not all(isinstance(c, str) for c in cols):
                    raise ValueError("columns 必须是字符串数组")
                check_header(cols)
            if "row_count" in spec:
                n = spec["row_count"]
                if type(n) is not int or n < 0:
                    raise ValueError("row_count 必须为非负整数")
            self.contracts[path] = spec
        self.pending = set(self.contracts)
        self.remaining = repairs
        self.stopped = False
        self.errors = []

    def reject(self, path, exc):
        if not self.contracts or path in self.contracts:
            self.pending.add(path)
        self.stopped = self.remaining == 0
        if not self.stopped:
            self.remaining -= 1
        self.errors.append(exc.details["error_code"])
        return json.dumps(
            {
                "status": "failed",
                "message": "导出验证失败",
                "file_path": str(path),
                "retryable": not self.stopped,
                **exc.details,
            },
            ensure_ascii=False,
        )

    def before_stop(self):
        if not self.pending or self.stopped:
            return None
        path = sorted(self.pending)[0]
        return self.reject(
            path,
            InvalidExport(
                "MISSING_OUTPUT",
                "尚未交付，请修正后重新导出。",
                expected=self.contracts.get(path, {}),
            ),
        )

    def publish(self, file_path, header, rows, sources=None):
        target = Path(os.path.abspath(file_path))
        temp = None
        try:
            if target.suffix.lower() == ".xlsx":
                raise InvalidExport("WRONG_FORMAT", "XLSX 必须使用 write_workbook。")
            if self.contracts and target not in self.contracts:
                raise InvalidExport(
                    "UNEXPECTED_OUTPUT",
                    "仅导出到约定路径。",
                    allowed=list(map(str, self.contracts)),
                )
            if sources is not None and not sources:
                raise InvalidExport("EMPTY_SOURCES", "合并导出需至少一条查询。")
            check_header(header)
            for columns in sources or ():
                check_header(columns)
                missing = [c for c in header[1:] if c not in columns]
                if missing:
                    raise InvalidExport(
                        "MISSING_ALIAS", "用 AS 对齐列名，缺字段先询问用户。", missing=missing
                    )
            with NamedTemporaryFile(
                mode="w",
                dir=target.parent,
                suffix=".tmp",
                encoding="utf-8-sig",
                newline="",
                delete=False,
            ) as stream:
                temp = Path(stream.name)
                writer = csv.writer(stream)
                writer.writerow(header)
                writer.writerows(rows)
            validate_csv(temp, header, len(rows), self.contracts.get(target, {}))
            os.replace(temp, target)
            self.pending.discard(target)
        except InvalidExport as exc:
            return self.reject(target, exc)
        except (OSError, csv.Error, UnicodeError) as exc:
            return self.reject(
                target,
                InvalidExport("CSV_IO", "检查文件路径、占用和编码。", reason=type(exc).__name__),
            )
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return None

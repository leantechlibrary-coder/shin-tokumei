"""置換表の保存・読み込み・控え・xlsxへの書き出しと取り込み。

- 1事件1ファイル。拡張子は .tokumei。中身はDPAPIで暗号化（Excelでは開けない）。
- 保存先が「匿名化済み」フォルダの中なら止める。
- 上書きの前に控えを取る（同じフォルダに日時付き、暗号化したまま。新しい方から5世代残す）。
- xlsxへの書き出しは、PCの買い替えのためだけ。式として動きそうな値は文字として書く。
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import secure_file
from . import symbols as sym
from .paths import ANON_FOLDER_NAME, is_inside_anonymized, safe_filename, unique_path
from .protect import ProtectError, Protector
from .table import KINDS, Entry, ReplacementTable, TableError

EXT = ".tokumei"
BACKUP_SUFFIX = ".bak"
KEEP_BACKUPS = 5
TABLE_FORMAT = "shin-tokumei-table"

XLSX_HEADERS = ["記号", "実名", "種類"]
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class StorageError(Exception):
    """画面にそのまま出せる文にする。"""


@dataclass
class TableInfo:
    path: Path
    case_name: str | None  # 開けなかったときは None
    updated_at: str | None
    error: str | None = None


def check_table_folder(folder: Path) -> None:
    if is_inside_anonymized(folder):
        raise StorageError(
            f"置換表は「{ANON_FOLDER_NAME}」フォルダの中には置けません。"
            "AIに渡すファイルと混ざらないよう、別の場所を選んでください。"
        )


class TableStore:
    def __init__(self, folder: Path, protector: Protector):
        self.folder = Path(folder)
        self.protector = protector

    # ---- フォルダ ------------------------------------------------------

    def ensure_folder(self) -> None:
        check_table_folder(self.folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    # ---- 一覧 ---------------------------------------------------------

    def table_paths(self) -> list[Path]:
        if not self.folder.is_dir():
            return []
        return sorted(p for p in self.folder.glob(f"*{EXT}") if p.is_file() and not p.name.startswith("."))

    def list_tables(self, recent: dict[str, str] | None = None) -> list[TableInfo]:
        """最近使った順（recent の日時か、置換表の更新日時の新しい方）に並べて返す。"""
        recent = recent or {}
        infos = []
        for p in self.table_paths():
            try:
                t = self.load(p)
                infos.append(TableInfo(p, t.case_name, t.updated_at))
            except (StorageError, ProtectError) as e:
                infos.append(TableInfo(p, None, None, str(e)))

        def key(info: TableInfo) -> str:
            return max(recent.get(info.path.name, ""), info.updated_at or "")

        infos.sort(key=key, reverse=True)
        return infos

    # ---- 作る・読む・保存する -------------------------------------------

    def new_path(self, case_name: str) -> Path:
        return unique_path(self.folder / (safe_filename(case_name) + EXT))

    def create(self, case_name: str) -> tuple[ReplacementTable, Path]:
        case_name = case_name.strip()
        if not case_name:
            raise StorageError("事件名を入れてください。")
        self.ensure_folder()
        table = ReplacementTable(case_name=case_name)
        path = self.new_path(case_name)
        self.save(table, path)
        return table, path

    def load(self, path: Path) -> ReplacementTable:
        try:
            payload = secure_file.read(path, self.protector, TABLE_FORMAT)
            return ReplacementTable.from_dict(payload.get("table"))
        except (secure_file.SecureFileError, TableError) as e:
            raise StorageError(str(e)) from e

    def save(self, table: ReplacementTable, path: Path) -> None:
        path = Path(path)
        check_table_folder(path.parent)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            self._backup(path)
        payload = {"format": TABLE_FORMAT, "version": 1, "table": table.to_dict()}
        try:
            secure_file.write(path, payload, self.protector)
        except PermissionError as e:
            raise StorageError("置換表を保存できませんでした。ほかのアプリが使っていないか確かめてください。") from e
        except OSError as e:
            raise StorageError("置換表を保存できませんでした。") from e

    # ---- 控え ---------------------------------------------------------

    def backups_of(self, path: Path) -> list[Path]:
        path = Path(path)
        pat = re.compile(re.escape(path.stem) + r"\.\d{8}-\d{6}-\d{6}" + re.escape(EXT + BACKUP_SUFFIX) + "$")
        if not path.parent.is_dir():
            return []
        return sorted(p for p in path.parent.iterdir() if pat.match(p.name) and p.is_file())

    def _backup(self, path: Path) -> None:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dest = path.with_name(f"{path.stem}.{ts}{EXT}{BACKUP_SUFFIX}")
        shutil.copy2(path, dest)  # 暗号化したまま写す
        old = self.backups_of(path)
        for p in old[:-KEEP_BACKUPS]:
            try:
                p.unlink()
            except OSError:
                pass

    # ---- xlsx（PCの買い替え用） ----------------------------------------

    def export_xlsx(self, table: ReplacementTable, dest: Path) -> None:
        """暗号を外して xlsx に書き出す。画面側で「この表は外に出さないでください」を出してから呼ぶ。"""
        from openpyxl import Workbook

        dest = Path(dest)
        if is_inside_anonymized(dest.parent):
            raise StorageError(f"置換表は「{ANON_FOLDER_NAME}」フォルダの中には書き出せません。")
        wb = Workbook()
        ws = wb.active
        ws.title = "置換表"
        _put(ws, 1, 1, "事件名")
        _put(ws, 1, 2, table.case_name)
        for col, h in enumerate(XLSX_HEADERS, start=1):
            _put(ws, 3, col, h)
        for row, e in enumerate(table.entries, start=4):
            _put(ws, row, 1, sym.wrap(e.symbol))
            _put(ws, row, 2, e.real)
            _put(ws, row, 3, e.kind)
        ws.column_dimensions["A"].width = 18
        ws.column_dimensions["B"].width = 30
        ws.column_dimensions["C"].width = 14

        tmp = dest.with_name(f".{dest.name}.tmp.xlsx")
        try:
            wb.save(tmp)
            try:
                tmp.replace(dest)
            except PermissionError as e:
                raise StorageError(
                    "書き出し先のxlsxがExcelで開いたままのようです。Excelで閉じてから、もう一度書き出してください。"
                ) from e
        except PermissionError as e:
            raise StorageError("xlsxを書き出せませんでした。書き出し先を確かめてください。") from e
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def import_xlsx(self, src: Path) -> ReplacementTable:
        """export_xlsx で書き出した xlsx から置換表を作る（新しいPCで使う）。"""
        from openpyxl import load_workbook

        try:
            wb = load_workbook(src, read_only=True, data_only=True)
        except PermissionError as e:
            raise StorageError("xlsxがExcelで開いたままのようです。閉じてからもう一度選んでください。") from e
        except Exception as e:
            raise StorageError("xlsxを読めませんでした。") from e
        try:
            ws = wb.worksheets[0]
            rows = [tuple("" if v is None else str(v) for v in r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
        if len(rows) < 3 or rows[0][:1] != ("事件名",) or tuple(rows[2][:3]) != tuple(XLSX_HEADERS):
            raise StorageError("シンtokumeiで書き出したxlsxではないようです（1行目に事件名、3行目に記号・実名・種類）。")
        case_name = rows[0][1].strip() if len(rows[0]) > 1 else ""
        table = ReplacementTable(case_name=case_name or Path(src).stem)
        seen = set()
        for r in rows[3:]:
            r = tuple(r) + ("", "", "")
            symbol, real, kind = sym.strip_brackets(r[0]), r[1].strip(), r[2].strip()
            if not symbol and not real:
                continue
            if not sym.is_valid_symbol(symbol) or not real:
                raise StorageError(f"記号か実名が空の行があります（{r[0]}）。")
            if real in seen:
                raise StorageError(f"「{real}」が2回出てきます。")
            seen.add(real)
            table.entries.append(Entry(symbol, real, kind if kind in KINDS else "その他"))
        return table


def _put(ws, row: int, col: int, value: str) -> None:
    """文字として書く。式として動きそうな値（= + - @ で始まる）も、文字のまま残す。"""
    cell = ws.cell(row=row, column=col)
    cell.value = value
    cell.data_type = "s"
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        cell.quotePrefix = True

"""置換表の保存・読み込み・控え・xlsxへの書き出しと取り込み。

- 1事件1ファイル。拡張子は .tokumei。中身はDPAPIで暗号化（Excelでは開けない）。
- 保存先が「匿名化済み」フォルダの中なら止める。
- 上書きの前に控えを取る（保存先の中の「バックアップ」フォルダに日時付き、暗号化したまま。新しい方から5世代残す）。
  前の版で保存先に直接置いていた控えは、見つけたら「バックアップ」へ移す。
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
BACKUP_DIR_NAME = "バックアップ"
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


def _within(p: Path, folder: Path) -> bool:
    try:
        Path(p).resolve().relative_to(Path(folder).resolve())
        return True
    except (ValueError, OSError):
        return False


def check_output_folder(folder: Path, table_folder: Path | None) -> None:
    """匿名化したファイルの書き出し先を確かめる。置換表の保存先の中は選べない。"""
    if table_folder and _within(folder, table_folder):
        raise StorageError("匿名化したファイルは、置換表の保存先の中には書き出せません。別の場所を選んでください。")


def _backup_pattern(stem: str) -> re.Pattern:
    return re.compile(re.escape(stem) + r"\.\d{8}-\d{6}-\d{6}" + re.escape(EXT + BACKUP_SUFFIX) + "$")


_ANY_BACKUP = re.compile(r".+\.\d{8}-\d{6}-\d{6}" + re.escape(EXT + BACKUP_SUFFIX) + "$")


def move_tables(old: Path, new: Path) -> tuple[int, int]:
    """置換表の保存先を変えたときに、前の保存先の置換表と控えを新しい保存先へ移す。

    同じ名前があれば (2) を付ける（上書きしない）。戻り値：(移した数, 移せなかった数)。
    """
    old, new = Path(old), Path(new)
    check_table_folder(new)
    if not old.is_dir() or old.resolve() == new.resolve():
        return 0, 0
    moved = failed = 0
    items: list[tuple[Path, Path]] = []
    for p in sorted(old.glob(f"*{EXT}")):
        if p.is_file() and not p.name.startswith("."):
            items.append((p, new))
    for folder in (old, old / BACKUP_DIR_NAME):
        if folder.is_dir():
            for p in sorted(folder.iterdir()):
                if p.is_file() and _ANY_BACKUP.match(p.name):
                    items.append((p, new / BACKUP_DIR_NAME))
    for src, dest_dir in items:
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(unique_path(dest_dir / src.name)))
            moved += 1
        except OSError:
            failed += 1
    try:
        (old / BACKUP_DIR_NAME).rmdir()  # 空になっていれば消す
    except OSError:
        pass
    return moved, failed


class TableStore:
    def __init__(self, folder: Path, protector: Protector):
        self.folder = Path(folder)
        self.protector = protector

    # ---- フォルダ ------------------------------------------------------

    def ensure_folder(self) -> None:
        check_table_folder(self.folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    # ---- 一覧 ---------------------------------------------------------

    @property
    def backup_folder(self) -> Path:
        return self.folder / BACKUP_DIR_NAME

    def table_paths(self) -> list[Path]:
        if not self.folder.is_dir():
            return []
        return sorted(p for p in self.folder.glob(f"*{EXT}") if p.is_file() and not p.name.startswith("."))

    def list_tables(self, recent: dict[str, str] | None = None) -> list[TableInfo]:
        """最近使った順（recent の日時か、置換表の更新日時の新しい方）に並べて返す。"""
        recent = recent or {}
        self.move_old_backups()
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
        folder = path.parent / BACKUP_DIR_NAME
        if not folder.is_dir():
            return []
        pat = _backup_pattern(path.stem)
        return sorted(p for p in folder.iterdir() if pat.match(p.name) and p.is_file())

    def move_old_backups(self, folder: Path | None = None) -> int:
        """前の版で保存先に直接置いた控えを「バックアップ」へ移す。移した数を返す。移せないものはそのまま。"""
        folder = Path(folder) if folder else self.folder
        if not folder.is_dir():
            return 0
        n = 0
        for p in list(folder.iterdir()):
            if not (p.is_file() and _ANY_BACKUP.match(p.name)):
                continue
            dest = folder / BACKUP_DIR_NAME / p.name
            try:
                dest.parent.mkdir(exist_ok=True)
                if not dest.exists():
                    p.replace(dest)
                    n += 1
            except OSError:
                pass
        return n

    def _backup(self, path: Path) -> None:
        self.move_old_backups(path.parent)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dest = path.parent / BACKUP_DIR_NAME / f"{path.stem}.{ts}{EXT}{BACKUP_SUFFIX}"
        dest.parent.mkdir(exist_ok=True)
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

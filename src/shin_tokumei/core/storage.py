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
RETIRED_HEADER = "使わない記号"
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
    """匿名化したファイルの書き出し先を確かめる。置換表の保存先の中も、置換表の保存先を中に含む場所も選べない
    （AIに渡すフォルダに実名の一覧が混ざらないように）。"""
    if not table_folder:
        return
    if _within(folder, table_folder):
        raise StorageError("匿名化したファイルは、置換表の保存先の中には書き出せません。別の場所を選んでください。")
    if _within(table_folder, folder):
        raise StorageError("置換表の保存先を中に含むフォルダには、匿名化したファイルを書き出せません"
                           "（AIに渡すフォルダに実名の一覧が混ざるため）。別の場所を選んでください。")


def check_real_name_export(dest_folder: Path, output_folders) -> None:
    """実名の入った置換表（xlsx）の書き出し先を確かめる。「匿名化済み」と、匿名化したファイルの書き出し先の中は選べない。"""
    if is_inside_anonymized(dest_folder):
        raise StorageError(f"置換表は「{ANON_FOLDER_NAME}」フォルダの中には書き出せません。")
    for out in output_folders:
        if out and _within(dest_folder, out):
            raise StorageError("置換表は、匿名化したファイルの書き出し先の中には書き出せません"
                               "（AIに渡すファイルと混ざるため）。別の場所を選んでください。")


def _backup_pattern(stem: str) -> re.Pattern:
    return re.compile(re.escape(stem) + r"\.\d{8}-\d{6}-\d{6}" + re.escape(EXT + BACKUP_SUFFIX) + "$")


_ANY_BACKUP = re.compile(r".+\.\d{8}-\d{6}-\d{6}" + re.escape(EXT + BACKUP_SUFFIX) + "$")


def _backup_stem(name: str) -> str:
    """控えの名前（事件.20261201-101010-000001.tokumei.bak）から、置換表の名前（事件）を取り出す。"""
    return re.sub(r"\.\d{8}-\d{6}-\d{6}" + re.escape(EXT + BACKUP_SUFFIX) + "$", "", name)


def _free_stem(new: Path, stem: str) -> str:
    """新しい保存先で、置換表にも控えにもまだ使われていない名前。使われていれば (2), (3) … を付ける。"""
    n = 1
    while True:
        cand = stem if n == 1 else f"{stem}({n})"
        pat = _backup_pattern(cand)
        backups = new / BACKUP_DIR_NAME
        taken = (new / f"{cand}{EXT}").exists() or (
            backups.is_dir() and any(pat.match(p.name) for p in backups.iterdir()))
        if not taken:
            return cand
        n += 1


def check_backup_folder(folder: Path) -> None:
    """保存先の「バックアップ」が、フォルダでないもの（同じ名前のファイル）になっていないか確かめる。"""
    b = Path(folder) / BACKUP_DIR_NAME
    if b.exists() and not b.is_dir():
        raise StorageError(
            f"置換表の保存先（{folder}）に「{BACKUP_DIR_NAME}」という名前のファイルがあるため、控えを置けません。"
            f"そのファイルの名前を変えるか別の場所へ移してから、もう一度やってください。")


def _same_bytes(a: Path, b: Path) -> bool:
    return a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()


def move_tables(old: Path, new: Path) -> tuple[int, int]:
    """置換表の保存先を変えたときに、前の保存先の置換表と控えを新しい保存先へ移す。

    置換表とその控えはひとまとまりで移す。同じ名前の置換表か控えがあれば、置換表も控えも同じ (2) の名前にする
    （上書きせず、ほかの置換表の控えと混ぜない）。移すときは、新しい保存先に一時的な名前で写して中身が同じか
    確かめてから名前を付け、それから前のファイルを消す。途中で失敗したら写したものを消して、そのまとまりは
    前の保存先にそのまま残す。戻り値：(移したファイルの数, 前の保存先に残したファイルの数)。
    """
    old, new = Path(old), Path(new)
    check_table_folder(new)
    if not old.is_dir() or old.resolve() == new.resolve():
        return 0, 0
    check_backup_folder(new)
    groups: dict[str, list[tuple[Path, bool]]] = {}  # 置換表の名前 → [(ファイル, 控えか)]
    for p in sorted(old.glob(f"*{EXT}")):
        if p.is_file() and not p.name.startswith("."):
            groups.setdefault(p.stem, []).append((p, False))
    for folder in (old, old / BACKUP_DIR_NAME):
        if folder.is_dir():
            for p in sorted(folder.iterdir()):
                if p.is_file() and _ANY_BACKUP.match(p.name):
                    groups.setdefault(_backup_stem(p.name), []).append((p, True))
    moved = failed = 0
    for stem, files in groups.items():
        ok = _move_group(new, stem, files)
        if ok:
            moved += len(files)
        else:
            failed += len(files)
    try:
        (old / BACKUP_DIR_NAME).rmdir()  # 空になっていれば消す
    except OSError:
        pass
    return moved, failed


def _move_group(new: Path, stem: str, files: list[tuple[Path, bool]]) -> bool:
    """1つの置換表とその控えを移す。全部移せたら True。移せなければ前の保存先にそのまま残して False。"""
    placed: list[Path] = []
    temps: list[Path] = []
    try:
        new.mkdir(parents=True, exist_ok=True)
        target = _free_stem(new, stem)
        plan: list[tuple[Path, Path]] = []
        for src, is_backup in files:
            if is_backup:
                dest = new / BACKUP_DIR_NAME / (target + src.name[len(stem):])
            else:
                dest = new / f"{target}{EXT}"
            if dest.exists():
                return False
            plan.append((src, dest))
        # 1) 一時的な名前で写して、中身が同じか確かめる
        staged: list[tuple[Path, Path, Path]] = []
        for src, dest in plan:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.moving")
            temps.append(tmp)
            shutil.copy2(src, tmp)
            if not _same_bytes(src, tmp):
                raise OSError("copy mismatch")
            staged.append((src, tmp, dest))
        # 2) 名前を付ける
        for _src, tmp, dest in staged:
            if dest.exists():
                raise OSError("dest exists")
            tmp.replace(dest)
            temps.remove(tmp)
            placed.append(dest)
        # 3) 前のファイルを消す。置換表が消せなければ、2つに分かれないよう写したほうを消して残す
        for src, is_backup in sorted(files, key=lambda f: f[1]):
            if not is_backup:
                src.unlink()
        for src, is_backup in files:
            if is_backup:
                try:
                    src.unlink()
                except OSError:
                    pass  # 控えが前の保存先にも残るだけ（暗号化したまま）
        return True
    except OSError:
        for p in temps + placed:
            try:
                p.unlink()
            except OSError:
                pass
        return False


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
        check_backup_folder(path.parent)
        self.move_old_backups(path.parent)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dest = path.parent / BACKUP_DIR_NAME / f"{path.stem}.{ts}{EXT}{BACKUP_SUFFIX}"
        try:
            dest.parent.mkdir(exist_ok=True)
            shutil.copy2(path, dest)  # 暗号化したまま写す
        except OSError as e:
            raise StorageError("置換表の控えを作れなかったので、保存をやめました。保存先に書き込めるか確かめてください。") from e
        old = self.backups_of(path)
        for p in old[:-KEEP_BACKUPS]:
            try:
                p.unlink()
            except OSError:
                pass

    # ---- xlsx（PCの買い替え用） ----------------------------------------

    def export_xlsx(self, table: ReplacementTable, dest: Path, output_folders=()) -> None:
        """暗号を外して xlsx に書き出す。画面側で「この表は外に出さないでください」を出してから呼ぶ。

        output_folders：匿名化したファイルの書き出し先（この中には書き出さない）。
        """
        from openpyxl import Workbook

        dest = Path(dest)
        check_real_name_export(dest.parent, output_folders)
        wb = Workbook()
        ws = wb.active
        ws.title = "置換表"
        _put(ws, 1, 1, "事件名")
        _put(ws, 1, 2, table.case_name)
        if table.retired:  # 前に使って消した記号（取り込んだあとも使い回さないように）
            _put(ws, 2, 1, RETIRED_HEADER)
            _put(ws, 2, 2, "、".join(table.retired))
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
        if rows[1][:1] == (RETIRED_HEADER,) and len(rows[1]) > 1:
            table.retired = [x for x in (sym.strip_brackets(v.strip()) for v in rows[1][1].split("、"))
                             if sym.is_valid_symbol(x)]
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

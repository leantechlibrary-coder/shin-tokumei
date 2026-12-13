"""Word・Excel・テキスト・CSV の匿名化：1件ずつの状態、画面に出す文、書き出し。

- 見つけ方と確認の仕組みは PDF と同じ（pdf_anon.AnonSession）。1文字違いは拾わない（use_fuzzy=False）。
- 書き出しは、置換表の語を記号にしたファイルを作り（office.anonymize）、確かめ直して（office.find_leftovers）、
  ファイル名も確かめてから、一時ファイルに書いて名前を付け替える。元のファイルは読むだけ。
- 決めていない推定は書き出しを止めない（画面で確かめる）。書き出しは置換表だけで置き換える。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from . import applog
from .detect import CANDIDATE, TABLE, DictionaryError, Hit, key_of, names_in_filename
from .office import OfficeDoc, OfficeError, OfficeLeftover, Replacer, anonymize_with_notes, find_leftovers, read_office
from .pdf_anon import AnonSession, default_output_dir, filename_leftovers, output_name
from .paths import unique_path
from .secure_file import atomic_write_bytes
from .table import ReplacementTable

AI_NOTICE = ("文中の【氏名A】【住所B】のような【】で囲まれた語は、匿名化のための記号です。"
             "【】も中の文字も一切変えず、そのままの形で使ってください。")


@dataclass
class OfficeJob:
    """1件のファイルの状態（PdfJob と同じ形で、AnonSession から使える）。"""

    path: Path
    doc: OfficeDoc | None = None
    error: str | None = None
    hits: dict[int, list[Hit]] = field(default_factory=dict)
    filename_names: list[str] = field(default_factory=list)
    output: Path | None = None
    notes: list[str] = field(default_factory=list)  # 書き出したときに知らせること
    replaced: Path | None = None  # 書き出し直しで置き換えた（消した）、前に書き出したファイル
    old_notes: list[str] = field(default_factory=list)  # 前に書き出したファイルを残したときの知らせ
    output_sha: str | None = None  # 書き出したときの中身の SHA-256（あとで変えられたか見分ける）

    def all_hits(self):
        for i in sorted(self.hits):
            for h in self.hits[i]:
                yield i, h

    def count(self, status: str) -> int:
        return sum(1 for _, h in self.all_hits() if h.status == status)

    @property
    def warnings(self) -> list[str]:
        return self.doc.warnings if self.doc else []


def new_session(table: ReplacementTable, splitter=None) -> AnonSession:
    return AnonSession(table, splitter, use_fuzzy=False)


def load(session: AnonSession, job: OfficeJob) -> None:
    """読んで調べる。読めないファイル（パスワード付きなど）はそのファイルだけエラーにする。"""
    try:
        job.doc = read_office(job.path)
        job.filename_names = names_in_filename(job.path.stem)
        session.analyze(job)
        job.error = None
    except (OfficeError, DictionaryError) as e:
        job.doc = None
        job.error = str(e)
    except Exception as e:  # 壊れたファイルで思わぬ形の例外が出ても、ほかのファイルは続ける
        applog.error("office_load", e)
        job.doc = None
        job.error = "ファイルを読めませんでした。壊れているか、扱えない形のようです。"


@dataclass
class Span:
    """画面に出す文の一部。kind は "plain" / "symbol"（置き換えた記号）/ "candidate"（推定した候補）。"""

    text: str
    kind: str = "plain"
    word: str = ""  # candidate のとき、元の語


def preview_spans(session: AnonSession, job: OfficeJob, index: int) -> list[Span]:
    """1まとまりの文を、置き換えたあとの形で、記号と候補の印つきで返す。"""
    unit = job.doc.units[index]
    text = unit.text
    hits = sorted((h for h in job.hits.get(index, []) if h.status in (TABLE, CANDIDATE)), key=lambda h: h.start)
    out: list[Span] = []
    pos = 0
    for h in hits:
        if h.start < pos:
            continue
        if h.start > pos:
            out.append(Span(text[pos:h.start]))
        if h.status == TABLE and h.symbol:
            out.append(Span(f"【{h.symbol}】", "symbol"))
        else:
            out.append(Span(text[h.start:h.end], "candidate", h.text))
        pos = h.end
    if pos < len(text):
        out.append(Span(text[pos:]))
    return out


def preview_text(session: AnonSession, job: OfficeJob, index: int) -> str:
    return "".join(s.text for s in preview_spans(session, job, index))


@dataclass
class OfficeExportResult:
    output: Path | None
    leftovers: list[OfficeLeftover]
    notes: list[str] = field(default_factory=list)
    replaced: Path | None = None  # 前に書き出したファイルを、新しいものに置き換えたとき
    old_notes: list[str] = field(default_factory=list)  # 前に書き出したファイルを残したとき


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def export(job: OfficeJob, table: ReplacementTable, out_dir: Path, rejected: set[str] = frozenset()) -> OfficeExportResult:
    """書き出す。確かめ直しで語が残っていれば保存せず、残っている場所を返す。

    この画面で前に書き出したファイル（置換表に語を足して書き出し直すとき）は、古い内容（隠れていない語が
    あるかもしれない）なので置き換える。ただし置き換えるのは、同じフォルダにあって、中身がこのツールが
    書いたときのまま（SHA-256 が同じ）のときだけ。書き出したあとに直されたファイルや、ほかのフォルダの
    ファイルは残し、新しいほうに (2) を付けて、古いほうが残っていることを知らせる。消せなかったときも知らせる。
    """
    if job.doc is None:
        raise OfficeError(job.error or "ファイルを読めていません。")
    applog.stage("office_export_build")
    try:
        data = job.path.read_bytes()
    except OSError as e:
        raise OfficeError("元のファイルを読めませんでした。ほかのアプリで開いていないか確かめてください。") from e
    out, notes = anonymize_with_notes(job.doc.kind, data, table, set(rejected))
    applog.stage("office_export_recheck")
    left = find_leftovers(job.doc.kind, out, table, set(rejected))
    name = output_name(job.path.stem, table, job.filename_names)
    for w in filename_leftovers(name, table, [n for n in job.filename_names if key_of(n) not in rejected]):
        left.append(OfficeLeftover("ファイル名", w))
    if left:
        applog.stage("office_export_blocked")
        return OfficeExportResult(None, left)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    wanted = out_dir / f"{name}{job.path.suffix.lower()}"
    old = job.output if job.output is not None and job.output.exists() else None
    replaced = None
    old_notes: list[str] = []
    ours = (old is not None and job.output_sha is not None and _sha256(old) == job.output_sha
            and _same_dir(old.parent, out_dir))
    if ours and old.name == wanted.name:
        path = old  # 前に書き出したファイルを、新しい内容で置き換える
        replaced = old
    else:
        path = unique_path(wanted)
    atomic_write_bytes(path, out)
    if old is not None and old != path:
        if ours:
            try:
                old.unlink()  # 名前が変わったとき（ファイル名の名前を置換表に足したときなど）は、前のファイルを消す
                replaced = old
            except OSError as e:
                applog.error("office_export_remove_old", e)
                old_notes.append(f"前に書き出した {old.name} を消せませんでした。古い内容（隠れていない語が"
                                 "あるかもしれません）のままなので、使わずに消してください。")
        elif not _same_dir(old.parent, out_dir):
            old_notes.append(f"前にほかのフォルダへ書き出した {old.name} は、そのまま残しています。古い内容"
                             "（隠れていない語があるかもしれません）なので、使わないでください。")
        else:
            old_notes.append(f"前に書き出した {old.name} は、書き出したあとに中身が変えられていたので、上書きせずに"
                             f"残しました。新しいほうは {path.name} です。古いほうには隠れていない語があるかもしれません。")
    job.output = path
    job.output_sha = hashlib.sha256(out).hexdigest()
    job.notes = notes
    job.replaced = replaced
    job.old_notes = old_notes
    applog.stage("office_export_done")
    return OfficeExportResult(path, [], notes, replaced, old_notes)


def describe_block(leftovers: list[OfficeLeftover]) -> str:
    """書き出さなかった理由を、利用者が読める文にする。"""
    places = list(dict.fromkeys(lo.where for lo in leftovers))
    words = list(dict.fromkeys(lo.word for lo in leftovers))
    shown = "、".join(words[:5]) + ("ほか" if len(words) > 5 else "")
    return (f"書き出しませんでした。書き出す前の確かめ直しで、{'・'.join(places[:6])}に"
            f"置換表の語や番号（{shown}）が残っていました。")


__all__ = ["AI_NOTICE", "OfficeExportResult", "OfficeJob", "Span", "default_output_dir", "describe_block", "export",
           "load", "new_session", "preview_spans", "preview_text", "Replacer"]

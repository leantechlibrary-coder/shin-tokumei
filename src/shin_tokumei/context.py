"""アプリ全体で使い回すもの（暗号化、設定、置換表の保存先）をまとめる。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .core.fixed_phrases import FixedPhrase
from .core.namesplit import NameSplitter, default_splitter
from .core.protect import Protector
from .core.settings import Settings, SettingsStore
from .core.storage import TableStore, check_output_folder, check_table_folder
from .core.table import ReplacementTable


@dataclass
class AppContext:
    protector: Protector
    settings_store: SettingsStore
    settings: Settings = field(default=None)  # type: ignore[assignment]
    splitter: NameSplitter = field(default_factory=default_splitter)
    # 置換表を書き換える画面（PDF・Word/Excel）で、いま開いているもの。開いている間は置換表の保存先を変えない
    editors: list = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        if self.settings is None:
            self.settings = self.settings_store.load()

    # ---- 置換表 -------------------------------------------------------

    @property
    def needs_first_run(self) -> bool:
        return not self.settings.table_folder

    def set_table_folder(self, folder: Path) -> None:
        check_table_folder(Path(folder))
        for out in (self.settings.pdf_output_dir, self.settings.office_output_dir):
            if out:
                check_output_folder(Path(out), Path(folder))
        Path(folder).mkdir(parents=True, exist_ok=True)
        self.settings.table_folder = str(folder)
        self.save_settings()

    def editor_opened(self, win) -> None:
        self.editors.append(win)

    def editor_closed(self, win) -> None:
        if win in self.editors:
            self.editors.remove(win)

    def table_store(self) -> TableStore:
        if not self.settings.table_folder:
            raise RuntimeError("置換表の保存先がまだ決まっていません。")
        return TableStore(Path(self.settings.table_folder), self.protector)

    def open_for_use(self, table: ReplacementTable, path: Path) -> ReplacementTable:
        """機能に入る前に呼ぶ: いつもの語句を置換表へ入れ、最近使ったものとして覚える。"""
        before = [(e.symbol, e.real, e.kind) for e in table.entries]
        table.merge_fixed_phrases(self.load_phrases())
        if [(e.symbol, e.real, e.kind) for e in table.entries] != before:
            self.table_store().save(table, path)
        self.settings.mark_used(path)
        self.save_settings()
        return table

    # ---- 設定 ---------------------------------------------------------

    def save_settings(self) -> None:
        self.settings_store.save(self.settings)

    def load_phrases(self) -> list[FixedPhrase]:
        return self.settings_store.load_phrases()

    def save_phrases(self, phrases: list[FixedPhrase]) -> None:
        self.settings_store.save_phrases(phrases)

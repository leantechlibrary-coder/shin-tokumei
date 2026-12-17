"""アプリの設定。

- settings.json: 置換表の保存先、匿名化したPDF・Word/Excel/その他の書き出し先、最近使った置換表、
  クリップボードを消すまでの秒数など。書き出し先が空なら、元のファイルと同じフォルダの「匿名化済み」に書き出す。
  実名は入れない（「最近使った」は置換表のファイル名と日時だけ）。
- いつもの語句: 自分の名前など実名が入るので、置換表と同じく暗号化して別ファイルに置く。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import secure_file
from .fixed_phrases import FixedPhrase, PhraseError
from .paths import app_data_dir
from .protect import Protector

SETTINGS_FILE = "settings.json"
PHRASES_FILE = "fixed_phrases.tokumei"
PHRASES_FORMAT = "shin-tokumei-fixed-phrases"
DEFAULT_CLIPBOARD_SECONDS = 120


@dataclass
class Settings:
    table_folder: str | None = None
    recent: dict[str, str] = field(default_factory=dict)  # 置換表のファイル名 → 最後に使った日時
    clipboard_clear_seconds: int = DEFAULT_CLIPBOARD_SECONDS
    pdf_output_dir: str | None = None  # 匿名化したPDFの書き出し先（None なら元のファイルの隣の「匿名化済み」）
    office_output_dir: str | None = None  # Word・Excel・その他の書き出し先（同上）

    def mark_used(self, table_path: Path) -> None:
        self.recent[Path(table_path).name] = datetime.now().isoformat(timespec="seconds")
        # 古いものは落とす（50件まで）
        if len(self.recent) > 50:
            keep = sorted(self.recent.items(), key=lambda kv: kv[1], reverse=True)[:50]
            self.recent = dict(keep)


class SettingsStore:
    def __init__(self, protector: Protector, base_dir: Path | None = None):
        self.base_dir = Path(base_dir) if base_dir else app_data_dir()
        self.protector = protector

    @property
    def settings_path(self) -> Path:
        return self.base_dir / SETTINGS_FILE

    @property
    def phrases_path(self) -> Path:
        return self.base_dir / PHRASES_FILE

    def load(self) -> Settings:
        try:
            d = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return Settings()
        except (OSError, json.JSONDecodeError):
            return Settings()  # 壊れていたら初期値で始める（実名は入っていない）
        s = Settings()
        if isinstance(d.get("table_folder"), str):
            s.table_folder = d["table_folder"]
        if isinstance(d.get("recent"), dict):
            s.recent = {str(k): str(v) for k, v in d["recent"].items()}
        sec = d.get("clipboard_clear_seconds")
        if isinstance(sec, int) and 5 <= sec <= 3600:
            s.clipboard_clear_seconds = sec
        old = d.get("last_output_dir")  # 前の版はPDFとWord・Excelで同じ書き出し先だった
        for key in ("pdf_output_dir", "office_output_dir"):
            v = d.get(key, old)
            if isinstance(v, str) and v:
                setattr(s, key, v)
        return s

    def save(self, s: Settings) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        data = {
            "table_folder": s.table_folder,
            "recent": s.recent,
            "clipboard_clear_seconds": s.clipboard_clear_seconds,
            "pdf_output_dir": s.pdf_output_dir,
            "office_output_dir": s.office_output_dir,
        }
        secure_file.atomic_write_bytes(
            self.settings_path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        )

    def load_phrases(self) -> list[FixedPhrase]:
        if not self.phrases_path.exists():
            return []
        payload = secure_file.read(self.phrases_path, self.protector, PHRASES_FORMAT)
        out = []
        for d in payload.get("phrases", []):
            try:
                out.append(FixedPhrase.from_dict(d))
            except (PhraseError, KeyError, TypeError):
                continue
        return out

    def save_phrases(self, phrases: list[FixedPhrase]) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        payload = {"format": PHRASES_FORMAT, "version": 1, "phrases": [p.to_dict() for p in phrases]}
        secure_file.write(self.phrases_path, payload, self.protector)

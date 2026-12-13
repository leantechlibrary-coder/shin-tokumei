"""開発・ビルド用：OCRのモデルを Hugging Face から取ってきて models/onnx/ に置く。

アプリ自身はモデルを取りに行かない（ネットに出ない）。このスクリプトは開発のPCとビルド（GitHub Actions）でだけ使う。
取ってくる版は src/shin_tokumei/core/ocr_engine.py の HF_REVISIONS に固定し、SHA-256 が合わなければ置かない。

使い方: python scripts/fetch_models.py
"""

from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from shin_tokumei.core.ocr_engine import HF_REVISIONS, MODEL_FILES, MODEL_SHA256  # noqa: E402

URL = "https://huggingface.co/PaddlePaddle/{name}_onnx/resolve/{rev}/{file}"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    out = ROOT / "models" / "onnx"
    ok = True
    for name, rev in HF_REVISIONS.items():
        for file in MODEL_FILES:
            rel = f"{name}/{file}"
            dest = out / name / file
            want = MODEL_SHA256[rel]
            if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == want:
                print(f"そろっています: {rel}")
                continue
            url = URL.format(name=name, rev=rev, file=file)
            print(f"取ってきます: {rel}")
            with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 (固定のURL)
                data = r.read()
            got = hashlib.sha256(data).hexdigest()
            if got != want:
                print(f"ハッシュが合いません: {rel}", file=sys.stderr)
                ok = False
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(dest)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

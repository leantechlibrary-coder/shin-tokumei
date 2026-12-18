#!/usr/bin/env bash
# 作業が「終わった」と言ってよいかを決めるチェック。CIも同じものを回す。
# 通れば0、どこかで失敗すれば0以外で終わる。
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  if command -v python >/dev/null 2>&1; then PY=python; else PY=python3; fi
fi

export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}"  # 画面のテストを窓なしで回す
export PYTHONUTF8=1  # Windowsで日本語を表示するため

echo "== テスト =="
"$PY" -m pytest -q -rs

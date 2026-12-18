#!/usr/bin/env bash
# 作業が「終わった」と言ってよいかを決めるチェック。CIも同じものを回す。
# 通れば0、どこかで失敗すれば0以外で終わる。
set -euo pipefail
cd "$(dirname "$0")/.."

# Python 3.12以上を探す（Windowsの python は Microsoft Store の入口だけのことがあるので、動くかを確かめる）
if [ -n "${PYTHON:-}" ]; then
  PY=("$PYTHON")
else
  PY=()
  for c in python python3 "py -3"; do
    read -r -a cand <<< "$c"
    if "${cand[@]}" -c 'import sys; sys.exit(sys.version_info < (3, 12))' >/dev/null 2>&1; then
      PY=("${cand[@]}"); break
    fi
  done
  if [ ${#PY[@]} -eq 0 ]; then
    echo "Python 3.12以上が見つかりません" >&2; exit 1
  fi
fi

export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}"  # 画面のテストを窓なしで回す
export PYTHONIOENCODING=utf-8  # Windowsで日本語を表示するため（ファイルの読み書きの既定は変えない）

echo "== テスト =="
"${PY[@]}" -m pytest -q -rs

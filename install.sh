#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# rules-sync installer
#
# ~/.local/bin/rules-sync へシンボリックリンクを配置する．
# 既存の別ファイル・別リンクは上書きせず，エラーで終了する．
#
# 使い方:
#   ./install.sh
# =============================================================================

repoDir="$(CDPATH= cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
sourcePath="$repoDir/bin/rules-sync"
binDir="$HOME/.local/bin"
linkPath="$binDir/rules-sync"

if ! command -v python3 >/dev/null 2>&1; then
  echo "エラー: python3 が見つかりません．Python 3 をインストールしてください．" >&2
  exit 1
fi

if [ ! -x "$sourcePath" ]; then
  echo "エラー: 実行権限がありません．chmod +x \"$sourcePath\" を実行してください．" >&2
  exit 1
fi

if [ -L "$linkPath" ] && [ "$(readlink "$linkPath")" = "$sourcePath" ]; then
  echo "配置済み: $linkPath -> $sourcePath"
elif [ -e "$linkPath" ] || [ -L "$linkPath" ]; then
  echo "エラー: 別のファイルがあるため中止しました．確認してから移動してください: $linkPath" >&2
  exit 1
else
  mkdir -p "$binDir"
  ln -s "$sourcePath" "$linkPath"
  echo "配置: $linkPath -> $sourcePath"
fi

case ":$PATH:" in
  *":$binDir:"*) ;;
  *) echo "注意: $binDir が PATH にありません．シェルの設定に追加してください．" >&2 ;;
esac

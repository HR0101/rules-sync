# rules-sync

Claude Code / Codex CLI / Gemini CLI / GitHub Copilot CLI / Antigravity CLI の規約ファイルを，1つの正本から同期・検証する CLI です．Python 3 の標準ライブラリだけで動きます．設計は [DESIGN.md](DESIGN.md) にあります．

## 動作環境

- macOS または Linux
- Python 3.9 以降（3.9 と 3.12 で確認済み）
- Git

Windows では動作を確認していません．`install.sh` は bash 用なので，WSL で使ってください．

## 導入

```bash
git clone https://github.com/HR0101/rules-sync.git
cd rules-sync
./install.sh
```

`install.sh` は `~/.local/bin/rules-sync` へリンクを置きます．`~/.local/bin` が `PATH` にない場合は，注意を表示するのでシェルの設定に追加してください．リンク先は clone したディレクトリなので，導入後に移動や削除をすると動かなくなります．更新は `git pull`，取り外しは `rm ~/.local/bin/rules-sync` です．

## 使い方

同期したいリポジトリの中で実行します．`init` のあと，作成された `rules/core.md` に規約を書いてから同期してください．

```bash
rules-sync init  --scope repo             # .rules-sync.json と rules/core.md を作成
rules-sync sync  --scope repo --dry-run   # 書き込まずに変更対象と増減行数を確認
rules-sync sync  --scope repo             # 同期
rules-sync check --scope repo --json      # 検証（読み取り専用）
```

- `--scope` は `global`，`repo`，`all` から選びます．省略時は `repo` です．
- `--targets claude,codex` で対象を絞れます．明示した対象は `enabled` の値にかかわらず処理します．
- `--source PATH` は，選んだすべてのスコープの正本を差し替えます．
- `--diff` は，`check` と `sync` で差分の本文も表示します．`--json` とは併用できません．
- `check --staged` は，作業ツリーではなくコミットされる内容を検証します．`--scope repo` でだけ使えます．
- `sync --adopt` は，正本と同じ文章がすでにあるファイルで，追記せずその文章をマーカーで囲みます．

書き換えるのは次のマーカーの内側だけです．マーカーがないファイルには末尾へ追記し，ファイルがなければ作成します．マーカーが壊れているファイルが1つでもあれば，何も書かずに終了します．

```markdown
<!-- rules-sync:start sha256=... -->
（正本の内容）
<!-- rules-sync:end -->
```

書き込みは，全ファイルのバックアップと一時ファイルがそろってから始めます．権限や容量の不足では，どのファイルも変わりません．最後の置換の途中で失敗した場合は，置換済みのファイルを表示します．自動では戻さないので，必要ならバックアップから戻してください．

## 正本と設定

| スコープ | 正本 | 対象定義の上書き | バックアップ先 |
| --- | --- | --- | --- |
| `global` | `~/.config/rules-sync/global-core.md` | `~/.config/rules-sync/targets.json` | `~/.local/state/devflow/backups/rules-sync/<timestamp>/` |
| `repo` | `rules/core.md`（なければグローバル正本） | `.rules-sync.json` | `<git-dir>/devflow/backups/<timestamp>/` |

既定の対象は [config/targets.default.json](config/targets.default.json) です．上書き用の設定には，`name` が同じ項目の差分だけを書けます．`enabled` は `true`，`false`，`"auto"`（ファイルが存在するときだけ有効）のいずれかです．

既定では，使っていない CLI の規約ファイルも作成します．不要な対象は，`sync` の前に `enabled` を `false` にしてください．

```json
{
  "schemaVersion": 1,
  "repo": { "targets": [{ "name": "gemini", "enabled": false }] }
}
```

`agy` はパスを設定するまで対象になりません．使う場合は次のように指定します．

```json
{
  "schemaVersion": 1,
  "repo": { "targets": [{ "name": "agy", "path": "agy が読むファイルのパス" }] }
}
```

`init --scope repo` は，グローバル正本があればその内容を `rules/core.md` へ写します．以後は独立した正本になるため，グローバル正本へ追従させたい場合は `rules/core.md` を置かないでください．GitHub Actions にはグローバル正本がないので，CI で検証するリポジトリでは `rules/core.md` をコミットします．

## 終了コードと JSON

| コード | 意味 |
| --- | --- |
| 0 | 正常．`check` では全対象が一致 |
| 1 | `check` が `drifted` / `missing_marker` / `missing_file` を検出 |
| 2 | 引数，設定，正本，Git，入出力のエラー |
| 3 | 想定外の内部エラー |

`check --json` は `schemaVersion: 1` の JSON を返します．`status` は `ok`，`out_of_sync`，`error` のいずれかです．原因を補足できる対象には `detail` が付きます．`drifted` の対象には `reason` も付きます．

| `reason` | 意味 |
| --- | --- |
| `outdated` | 正本だけが新しくなった．`sync` で反映できる |
| `edited` | マーカーの中が書き換えられた．`sync` は警告を出して正本の内容へ戻す |
| `unsynced` | 空のマーカーを置いただけで，まだ同期していない |

`--scope all` では各対象に `scope` が付き，スコープ別の正本とハッシュが `scopes` に入ります．このとき最上位の `sourcePath` と `rulesSha256` は `repo` の値です．

## 既存のグローバル規約を移行する

`~/.claude/CLAUDE.md` を正本へ写し，元の文章を `--adopt` でマーカーに囲みます．`--adopt` を付けないと末尾へ追記され，同じ規約が2回並びます．

```bash
mkdir -p ~/.config/rules-sync
cp ~/.claude/CLAUDE.md ~/.config/rules-sync/global-core.md
rules-sync sync --scope global --targets claude --adopt --dry-run   # 「マーカーで囲む」と出ることを確認
rules-sync sync --scope global --targets claude --adopt
```

この時点では，全文が共通規約になっています．Claude 固有の記述があれば，`~/.claude/CLAUDE.md` のマーカーの外へ写し，`global-core.md` から削除します．最後に，ほかの CLI も含めて同期します．

```bash
rules-sync sync --scope global --dry-run --diff
rules-sync sync --scope global
```

## gh-ci-bootstrap への接続

[gh-ci-bootstrap](https://github.com/HR0101/gh-ci-bootstrap) を使っている場合だけの，任意の設定です．

どちらも，`.rules-sync.json` があるリポジトリだけを検査します．検証自体ができなかった場合（終了コード 2 以上）は，警告を出して続行します．

`scripts/pre-commit-ci-check` には，`git diff --cached` でステージの有無を調べる `if` の直前に追加します．その `if` は削除だけのコミットを通すため，後ろに置くと規約ファイルの削除を見逃します．

```bash
# rules-sync: コミットされる規約が正本と一致するかを検証する
if command -v rules-sync >/dev/null 2>&1 && git cat-file -e :.rules-sync.json 2>/dev/null; then
  rulesStatus=0
  rules-sync check --scope repo --staged >&2 || rulesStatus=$?
  if [ "$rulesStatus" -eq 1 ]; then
    echo "[rules-sync] 規約が正本と一致しません．rules-sync sync --scope repo の結果を git add してください．" >&2
    exit 1
  elif [ "$rulesStatus" -ne 0 ]; then
    echo "[rules-sync] Warning: 検証できませんでした ($rulesStatus)．" >&2
  fi
fi
```

`bin/ci-check` には，最終行の `exec python3 "$CHECKER" "$@"` の直前に追加します．

```bash
# rules-sync: ci-check --staged のときだけ，コミットされる内容を検証する
if [ -f "$repo_root/.rules-sync.json" ] && command -v rules-sync >/dev/null 2>&1; then
  rulesOption=""
  case " $* " in *" --staged "*) rulesOption="--staged" ;; esac
  rulesStatus=0
  rules-sync check --scope repo ${rulesOption:+"$rulesOption"} >&2 || rulesStatus=$?
  if [ "$rulesStatus" -eq 1 ]; then
    echo "[rules-sync] 規約が正本と一致しません．rules-sync sync --scope repo を実行してください．" >&2
    exit 1
  elif [ "$rulesStatus" -ne 0 ]; then
    echo "[rules-sync] Warning: 検証できませんでした ($rulesStatus)．" >&2
  fi
fi
```

## テスト

```bash
python3 -m unittest discover -s tests -v
```

テストは一時ディレクトリを `HOME` とリポジトリに見立てて実行します．実環境の規約ファイルには触れません．

## ライセンス

[MIT License](LICENSE) です．

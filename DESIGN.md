# rules-sync 設計書（確定版）

## 1．概要と目的

`rules-sync` は，5種の AI CLI（Claude Code / Codex CLI / Gemini CLI / GitHub Copilot CLI / Antigravity CLI）が参照する規約ファイルを単一情報源（SSOT）から自動同期・検証し，グローバル環境と各リポジトリの両方で規約ドリフトを仕組みで防ぐ CLI である．

### 解決する課題

- `CLAUDE.md`（Claude Code），`AGENTS.md`（Codex），`GEMINI.md`（Gemini），`.github/copilot-instructions.md`（Copilot），`agy` 設定ファイルがグローバルと各リポジトリに分散しており，並列運用中に規約がズレる．
- 特に絵文字禁止，日本語の読点 `，`・句点 `．`，2スペースインデント，`camelCase`，外部依存ゼロといった独自規律は，各 AI の既定学習バイアスに強く引き戻される．
- リポジトリや worktree ごとに古いコピーが残ると，並列実行時の出力品質とレビュー再現性が崩れる．

### 設計原則と確定方針

- **実装言語・構成**：独立リポジトリ，**Python 3 標準ライブラリのみ（外部依存ゼロ）**．
- **同期スコープ（両対応）**：`--scope global|repo|all` で，**グローバル規約（`~/.claude/CLAUDE.md`，`~/.codex/AGENTS.md`，`~/.gemini/GEMINI.md` 等）と各リポジトリ直下の規約ファイル群の両方を統一管理**する．
- **非破壊・マーカー区間限定置換**：`<!-- rules-sync:start sha256=... -->` 〜 `<!-- rules-sync:end -->` の内側のみを置換し，グローバル固有設定やリポジトリ固有ルールを1バイトも壊さない．
- **安全デフォルト**：上書き前は必ず自動バックアップを作成し，`--dry-run` で事前差分確認が可能．
- **絵文字禁止・コード規約準拠**：2スペースインデント，camelCase，日本語コメント，定数化，明示的エラーハンドリング．

## 2．共通 `devflow` / `gh-ci-bootstrap` 契約との接続

- **バックアップ保存先**：
  - `--scope repo`：`$(git rev-parse --git-dir)/devflow/backups/<timestamp>/`（作業ツリーを汚さない）
  - `--scope global`：`~/.local/state/devflow/backups/rules-sync/<timestamp>/`
- **CI ゲート連携**：`gh-ci-bootstrap` の `pre-commit` および `ci-check` から `rules-sync check --scope repo --json` を呼び出し，ハッシュ不一致・マーカー欠落時は非ゼロ終了（`exit 1`）でブロックする．
- **`trilogue` 連携**：合議開始時に `rules-sync check --json` の `rulesSha256` を取得し，`$(git rev-parse --git-dir)/devflow/last-trilogue.json` へ記録して判定時の規約版を追跡可能にする．

## 3．CLI インターフェース

```text
rules-sync sync  [--scope global|repo|all] [--source PATH] [--targets LIST] [--dry-run]
rules-sync check [--scope global|repo|all] [--source PATH] [--targets LIST] [--json]
rules-sync init  [--scope global|repo]
```

### 各サブコマンドの仕様

1. **`rules-sync sync`**
   - 正本（`global` 既定：`~/.config/rules-sync/global-core.md`，`repo` 既定：`rules/core.md` またはグローバル正本へフォールバック）を読み込み，正規化済み本文の SHA-256 を算出する．
   - 対象スコープのファイル群を走査し，マーカー区間内のみを置換する．すでに同一ハッシュで一致しているファイルは書き換えもバックアップ作成もスキップする（冪等性）．
   - `--dry-run` 時は変更対象ファイルと差分要約のみを表示し，書き込みを行わない．
   - 実書き込み時は既存内容をバックアップ先へ退避したうえで，一時ファイル経由の `os.replace` で原子置換する．
2. **`rules-sync check`**
   - 読み取り専用．対象スコープの各ファイルからマーカー区間を抽出し，SHA-256 を正本と照合する．
   - 全対象が一致すれば `exit 0`，1件でも `drifted` / `missing_marker` / `missing_file` があれば `exit 1` を返す．
3. **`rules-sync init`**
   - 対象定義ファイル（`~/.config/rules-sync/targets.json` またはリポ内 `.rules-sync.json`）と正本テンプレートを初期化する．

## 4．対象マッピングとマーカー契約

### 既定ターゲット定義（`config/targets.default.json`）

- **`global` スコープ**：
  - `~/.claude/CLAUDE.md`
  - `~/.codex/AGENTS.md`
  - `~/.gemini/GEMINI.md`
  - `~/.copilot/copilot-instructions.md`（存在または設定有効時）
  - `agy` グローバル規約ファイル（`targets.json` で明示設定）
- **`repo` スコープ**：
  - `CLAUDE.md`
  - `AGENTS.md`
  - `GEMINI.md`
  - `.github/copilot-instructions.md`
  - `agy` リポ規約ファイル（`targets.json` で明示設定）

### マーカー書式（固有記述との共存）

```markdown
<!-- rules-sync:start sha256=e3b0c44298fc1c149afbf4c8996fb924 -->
（ここに正本の内容がそのまま展開される）
<!-- rules-sync:end -->
```

- マーカー外（上部のプロジェクト概要や下部の固有ルール）は一切変更しない．
- 対象ファイルにマーカーが存在しない場合は末尾へマーカーブロックを安全追記する．

### `rules-sync check --json` 出力スキーマ（`schemaVersion: 1`）

```json
{
  "schemaVersion": 1,
  "scope": "repo",
  "sourcePath": "/Users/Rhara/.config/rules-sync/global-core.md",
  "rulesSha256": "e3b0c44298fc1c149afbf4c8996fb924",
  "status": "ok",
  "targets": [
    {
      "path": "CLAUDE.md",
      "state": "synced",
      "actualSha256": "e3b0c44298fc1c149afbf4c8996fb924"
    }
  ]
}
```

## 5．`gh-ci-bootstrap` 共通コアとの役割分担

`rules-sync` が「5種 AI CLI へ同一規約を届けること（予防）」を担い，`gh-ci-bootstrap` の共通検査コア（`ci_core.py`）が「書かれたコード・文書が規約を守っていること（検査）」を担保する．

- **必須ブロック（`exit 1`）**：絵文字混入，シークレット混入，`、` / `。` 混入（コード文字列・引用 allowlist 除外），外部依存ゼロ違反（`Package.swift` 外部 URL や Python 非標準 `import`），`rules-sync check` 不一致．
- **警告のみ（`exit 0`）**：マジックナンバー候補，2スペースインデント違反候補．

## 6．ファイル構成（Python 3 標準ライブラリのみ）

```text
rules-sync/
├── DESIGN.md
├── bin/
│   └── rules-sync             # Python 3 標準ライブラリ単一実行ファイル
├── config/
│   └── targets.default.json   # global / repo 別の 5種 AI CLI 規約パス定義
├── tests/
│   └── test_rules_sync.py
└── install.sh                 # ~/.local/bin/rules-sync へのシンボリックリンク配置
```

## 7．段階的 MVP 実装計画

- **Step 1**：`--scope global|repo|all` の対象解決，SHA-256 算出，マーカー区間置換，`--dry-run`，バックアップ退避を含む `sync` を実装する．
- **Step 2**：読み取り専用の `check`（人間向け表示＋`--json`）を実装する．
- **Step 3**：既存の `~/.claude/CLAUDE.md` を正本へ移行して `--scope global` を稼働させ，`gh-ci-bootstrap` の `pre-commit` / `ci-check` へ `--scope repo` を接続する．

## 8．検証テストケース

1. **固有記述保護テスト**：マーカー前後に固有記述がある `CLAUDE.md` / `AGENTS.md` に対し `rules-sync sync` を実行し，マーカー外が1バイトも変化せずマーカー内のみ更新され，適切なバックアップ先へ退避されること．
2. **ドリフト検知テスト**：同期済みファイルのうち1つのマーカー内を1文字変更した際，`rules-sync check --json` が `exit 1` と該当ファイルの `state: "drifted"` を返すこと．
3. **冪等性・スコープ分離テスト**：`rules-sync sync --scope repo` を2回連続実行した際，2回目は書き換えもバックアップ生成も発生せず，かつ `--scope global` 側のファイルには一切触れないこと．
